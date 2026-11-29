"""Models per repository: a repository may choose its own model for a role, in place of
Settings > Models. An agent's own model still wins; small tasks stay the same everywhere."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.agent_registry import sync_builtin_agents
from assay.app_settings import (
    save_model_choices,
    save_repo_model_choices,
    save_review_effort,
    save_spending,
)
from assay.db.engine import session_scope
from assay.db.models import Agent, AnalysisRun
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.planning import PLAN_KEY
from assay.review.prompts import EXPLAINER, TRIAGE, VERIFIER
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness, Scenario

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
RISKY = "\n".join(
    [
        "with db.transaction():",
        "    row = repo.lock_for_update(order_id)",
        "    refund = Refund(amount=row.amount)",
        "    db.transaction_log(refund)",
        "    lock.release()",
        "    payments.refund(refund)",
    ]
)


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _client(h: Harness) -> TestClient:
    config = SecurityConfig("t", frozenset({"testserver"}), frozenset({"http://testserver"}))
    return TestClient(
        create_app(h.services, config),
        headers={"x-assay-token": "t", "origin": "http://testserver"},
    )


def _repo_id(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        return get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _models_sent(h: Harness, prompt: str) -> set[str]:
    """The models of the requests whose system prompt holds this stage's instructions."""
    found: set[str] = set()
    for request in h.anthropic.requests:
        system = request.get("system") or []
        texts = [block.get("text", "") for block in system if isinstance(block, dict)]
        if any(prompt.strip()[:200] in text for text in texts):
            found.add(str(request["model"]))
    return found


class TestApi:
    def test_a_repository_follows_settings_until_it_chooses(self, h: Harness) -> None:
        client = _client(h)
        repo_id = _repo_id(h)
        shown = client.get(f"/api/repos/{repo_id}/models").json()
        # Small tasks are not offered: they stay the same everywhere.
        assert list(shown["roles"]) == ["specialist", "combined", "deep", "verifier", "advisor"]
        assert shown["roles"]["specialist"] == {"model": SONNET, "default": SONNET, "chosen": False}
        assert OPUS in shown["suggestions"]

        saved = client.put(f"/api/repos/{repo_id}/models", json={"models": {"specialist": OPUS}})
        roles = saved.json()["roles"]
        assert roles["specialist"] == {"model": OPUS, "default": SONNET, "chosen": True}
        # Deep reviews left unchosen follow the repository's reviewers.
        assert roles["deep"] == {"model": OPUS, "default": OPUS, "chosen": False}
        # Settings > Models is unchanged.
        assert client.get("/api/settings/models").json()["roles"]["specialist"]["model"] == SONNET

        cleared = client.put(f"/api/repos/{repo_id}/models", json={"models": {"specialist": ""}})
        assert cleared.json()["roles"]["specialist"]["chosen"] is False

    def test_refuses_small_tasks_bad_ids_and_unknown_repositories(self, h: Harness) -> None:
        client = _client(h)
        repo_id = _repo_id(h)
        small = client.put(f"/api/repos/{repo_id}/models", json={"models": {"small": OPUS}})
        assert (small.status_code, small.json()["detail"]) == (422, "unknown role 'small'")
        bad = client.put(f"/api/repos/{repo_id}/models", json={"models": {"verifier": "gpt-5"}})
        assert bad.status_code == 422
        assert client.get("/api/repos/999/models").status_code == 404

    def test_the_test_buttons_include_repository_models(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            save_repo_model_choices(session, repo_id, {"verifier": "claude-fable-5-1"})
        assert "claude-fable-5-1" in h.services.models_in_use()

    def test_only_that_repository_changes(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            save_repo_model_choices(session, repo_id, {"verifier": "claude-fable-5-1"})
        assert h.services.model("verifier", repo_id) == "claude-fable-5-1"
        assert h.services.model("verifier", repo_id + 1) == h.services.model("verifier")
        assert h.services.model("verifier") != "claude-fable-5-1"


class TestAnalysis:
    def test_reviews_use_the_repository_s_models(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            save_repo_model_choices(session, repo_id, {"specialist": OPUS, "combined": OPUS})
            save_spending(session, 100.0, 100.0)
            sync_builtin_agents(session)
            agents = {a.slug: a for a in session.scalars(select(Agent))}
            # An agent with a model of its own keeps it.
            agents["correctness"].model_override = "claude-sonnet-5"
        run_id = _analyse(h)
        requests = h.agent_requests()
        assert requests["security"]["model"] == OPUS
        assert requests["correctness"]["model"] == "claude-sonnet-5"
        assert _models_sent(h, EXPLAINER) == {OPUS}
        # Small tasks stay on Settings > Models.
        assert _models_sent(h, TRIAGE) == {h.services.model("small")}
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.config["models"]["review"] == OPUS

    def test_verification_uses_the_repository_s_verifier(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            save_repo_model_choices(session, repo_id, {"verifier": "claude-fable-5-1"})
            save_spending(session, 100.0, 100.0)
        _analyse(h)
        assert _models_sent(h, VERIFIER) == {"claude-fable-5-1"}


class TestDeepReviews:
    def _risky(self, tmp_path: Path) -> tuple[Harness, int]:
        h = Harness(tmp_path, Scenario(head_files={"refunds.py": RISKY + "\n"}))
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            save_review_effort(session, repo_id, "auto")
            save_spending(session, 100.0, 100.0)
        return h, repo_id

    def test_a_repository_s_deep_model_wins(self, tmp_path: Path) -> None:
        h, repo_id = self._risky(tmp_path)
        with session_scope(h.sessions) as session:
            save_model_choices(session, {"deep": "claude-fable-5-1"})
            save_repo_model_choices(session, repo_id, {"deep": OPUS})
        run_id = _analyse(h)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.config[PLAN_KEY]["deep"]["model"] == OPUS
        assert h.agent_requests()["security"]["model"] == OPUS

    def test_no_deep_review_when_it_would_use_the_reviewers_model(self, tmp_path: Path) -> None:
        h, repo_id = self._risky(tmp_path)
        with session_scope(h.sessions) as session:
            save_repo_model_choices(session, repo_id, {"specialist": OPUS})
        run_id = _analyse(h)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            # Auto still reviews the risky PR closely, on the repository's reviewers' model.
            assert run.config[PLAN_KEY]["level"] == "high"
            assert "deep" not in run.config[PLAN_KEY]
        assert h.agent_requests()["security"]["model"] == OPUS
