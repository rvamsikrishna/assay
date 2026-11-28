"""Phase 3 step 6c: the spending cap and the go-ahead for large analyses."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.app_settings import save_spending
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AnalysisRun,
    Explanation,
    Finding,
    LlmCall,
    RunStatus,
    Severity,
)
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline.budget import OVER_CAP, estimate
from assay.pipeline.merge import FindingData, plan_clusters
from assay.pipeline.verify import stage_verify
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness

TOKEN = "test-session-token"
ORIGIN = "http://testserver"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture
def client(h: Harness, tmp_path: Path) -> TestClient:
    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=static)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


def _drain(h: Harness) -> None:
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


def _add(client: TestClient, h: Harness) -> tuple[int, int]:
    added = client.post("/api/prs", json={"urls": [h.url]}).json()["added"][0]
    _drain(h)
    return int(added["pr_id"]), int(added["run_id"])


def _limits(h: Harness, cap: float, ask_above: float) -> None:
    with session_scope(h.sessions) as session:
        save_spending(session, cap, ask_above)


def _agents(h: Harness, run_id: int) -> dict[str, AgentRun]:
    with h.sessions() as session:
        rows = session.scalars(select(AgentRun).where(AgentRun.run_id == run_id))
        return {a.agent_slug: a for a in rows}


class TestEstimate:
    def _usd(self, chars: int, agents: int) -> float:
        return estimate(
            chars,
            agents,
            specialist_model="claude-sonnet-5-5",
            verifier_model="claude-opus-5-5",
            small_model="claude-haiku-5-5",
            max_verifications=10,
        ).usd

    def test_grows_with_the_pack_and_the_agents(self) -> None:
        small, big = self._usd(10_000, 8), self._usd(400_000, 8)
        assert 0 < small < big
        assert self._usd(400_000, 2) < big

    def test_a_large_pr_is_estimated_above_the_default_threshold(self) -> None:
        # About 100k tokens of context and eight agents: worth asking before spending.
        assert self._usd(350_000, 8) > 1.0

    def test_parts(self) -> None:
        guess = estimate(
            7_000,
            12,
            specialist_model="claude-sonnet-5-5",
            verifier_model="claude-opus-5-5",
            small_model="claude-haiku-5-5",
            max_verifications=10,
        )
        # About 2.3 characters a token, as measured on real packs.
        assert (guess.pack_tokens, guess.agents, guess.verifications) == (3043, 12, 10)

    def _models_usd(self, models: list[str], advisor: str = "") -> float:
        return estimate(
            350_000,
            len(models),
            specialist_model="claude-sonnet-5-5",
            verifier_model="claude-opus-5-5",
            small_model="claude-haiku-5-5",
            max_verifications=10,
            review_models=models,
            advisor_model=advisor,
        ).usd

    def test_each_model_caches_the_pack_once(self) -> None:
        sonnet = "claude-sonnet-5-5"
        opus = "claude-opus-5-5"
        same = self._models_usd([sonnet, sonnet, sonnet])
        one_opus = self._models_usd([opus, sonnet, sonnet])
        two_opus = self._models_usd([opus, opus, sonnet])
        # A model of its own writes the pack again and costs more per token; a second agent on
        # it reads that copy, so it adds less than the first.
        assert same < one_opus < two_opus
        assert two_opus - one_opus < one_opus - same

    def test_an_advisor_costs_more(self) -> None:
        models = ["claude-sonnet-5-5"] * 3
        assert self._models_usd(models, "claude-opus-5-5") > self._models_usd(models)


class TestSettings:
    def test_defaults_and_changes(self, client: TestClient) -> None:
        assert client.get("/api/settings/spending").json() == {"cap_usd": 3.0, "ask_above_usd": 1.0}
        saved = client.put("/api/settings/spending", json={"cap_usd": 5.555, "ask_above_usd": 2})
        assert saved.json() == {"cap_usd": 5.55, "ask_above_usd": 2.0}
        assert client.get("/api/settings/spending").json()["cap_usd"] == 5.55

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ({"cap_usd": 0, "ask_above_usd": 0}, "The cap must be more than $0"),
            ({"cap_usd": 500, "ask_above_usd": 1}, "The cap must be more than $0"),
            ({"cap_usd": 2, "ask_above_usd": 3}, "Ask before analyses estimated above"),
        ],
    )
    def test_refusals(self, client: TestClient, body: dict[str, Any], message: str) -> None:
        response = client.put("/api/settings/spending", json=body)
        assert response.status_code == 422
        assert response.json()["detail"].startswith(message)

    def test_each_run_keeps_the_limits_it_was_queued_with(
        self, client: TestClient, h: Harness
    ) -> None:
        _limits(h, 4.0, 2.5)
        _, run_id = _add(client, h)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert (run.config["cost_cap"], run.config["ask_above"]) == (4.0, 2.5)
            assert run.config["estimate"]["usd"] < 2.5
            assert run.config["estimate"]["agents"] == 11


class TestApproval:
    def _waiting(self, client: TestClient, h: Harness) -> tuple[int, int]:
        _limits(h, 3.0, 0.0)
        pr_id, run_id = _add(client, h)
        detail = client.get(f"/api/prs/{pr_id}").json()
        run = detail["pr"]["run"]
        assert run["status"] == "waiting"
        assert run["estimate"]["usd"] > 0
        assert run["cost_cap"] == 3.0
        # Nothing has been sent to a model yet.
        assert h.anthropic.requests == []
        return pr_id, run_id

    def test_security_and_correctness_only(self, client: TestClient, h: Harness) -> None:
        pr_id, run_id = self._waiting(client, h)
        decided = client.post(
            f"/api/prs/{pr_id}/runs/{run_id}/decision", json={"choice": "required"}
        )
        assert decided.json() == {"status": "queued"}
        _drain(h)
        agents = _agents(h, run_id)
        assert agents["security"].status.value == "done"
        assert agents["correctness"].status.value == "done"
        assert agents["database"].status.value == "skipped"
        assert (
            agents["database"].selection_reason == "you chose to run only security and correctness"
        )
        with h.sessions() as session:
            purposes = set(session.scalars(select(LlmCall.purpose).where(LlmCall.run_id == run_id)))
            assert "triage" not in purposes
            assert "review:database" not in purposes
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.status is RunStatus.DONE

    def test_everything(self, client: TestClient, h: Harness) -> None:
        pr_id, run_id = self._waiting(client, h)
        client.post(f"/api/prs/{pr_id}/runs/{run_id}/decision", json={"choice": "all"})
        _drain(h)
        agents = _agents(h, run_id)
        assert agents["database"].status.value == "done"
        assert agents["design"].selected_by == "triage"

    def test_skip(self, client: TestClient, h: Harness) -> None:
        pr_id, run_id = self._waiting(client, h)
        client.post(f"/api/prs/{pr_id}/runs/{run_id}/decision", json={"choice": "skip"})
        run = client.get(f"/api/prs/{pr_id}").json()["pr"]["run"]
        assert run["status"] == "cancelled"
        assert run["error"].startswith("skipped by you at the cost estimate (about $")
        # A waiting run blocks a second one; a cancelled one does not.
        client.post(f"/api/prs/{pr_id}/analyse")
        assert client.get(f"/api/prs/{pr_id}").json()["pr"]["run"]["id"] != run_id

    def test_refusals(self, client: TestClient, h: Harness) -> None:
        pr_id, run_id = self._waiting(client, h)
        again = client.post(f"/api/prs/{pr_id}/analyse").json()
        assert again["run_id"] == run_id
        assert (
            client.post(f"/api/prs/999/runs/{run_id}/decision", json={"choice": "all"}).status_code
            == 404
        )
        client.post(f"/api/prs/{pr_id}/runs/{run_id}/decision", json={"choice": "skip"})
        late = client.post(f"/api/prs/{pr_id}/runs/{run_id}/decision", json={"choice": "all"})
        assert (late.status_code, late.json()["detail"]) == (
            409,
            "this analysis is not waiting for a decision",
        )


class TestCap:
    def test_stops_model_calls_once_reached(self, client: TestClient, h: Harness) -> None:
        # Triage alone costs more than this cap. The estimate is above it too, so say go.
        _limits(h, 0.0001, 0.0001)
        pr_id, run_id = _add(client, h)
        client.post(f"/api/prs/{pr_id}/runs/{run_id}/decision", json={"choice": "all"})
        _drain(h)
        agents = _agents(h, run_id)
        assert agents["security"].status.value == "skipped"
        assert agents["security"].selection_reason == f"not run: {OVER_CAP}"
        with h.sessions() as session:
            done = session.get(AnalysisRun, run_id)
            assert done is not None
            assert done.config["cap_reached"] is True
            explanation = session.scalar(select(Explanation).where(Explanation.run_id == run_id))
            assert explanation is not None
            assert explanation.error == f"skipped: {OVER_CAP}"
            purposes = list(
                session.scalars(select(LlmCall.purpose).where(LlmCall.run_id == run_id))
            )
            assert purposes == ["triage"]
            # The scanner still found the committed token, so the verdict is still right.
            assert done.verdict is not None
            assert done.verdict.value == "needs_changes"
            assert (done.verdict_reason or "").startswith("Needs changes:")
        detail = client.get(f"/api/prs/{pr_id}").json()
        headings = {x["slug"]: x for x in detail["headings"]}
        assert headings["tests"]["reason"] == f"'testing' skipped: not run: {OVER_CAP}"
        assert detail["done_run"]["cap_reached"] is True

    def test_verification_stops_at_the_cap(self, client: TestClient, h: Harness) -> None:
        _, run_id = _add(client, h)
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.config = {**run.config, "cost_cap": 0.0001}
            for finding in session.scalars(select(Finding).where(Finding.run_id == run_id)):
                if finding.verification.get("status") != "deterministic":
                    finding.verification = {"status": "not_run"}
        before = len(h.anthropic.requests)
        stage_verify(h.services, run_id)
        assert len(h.anthropic.requests) == before
        with h.sessions() as session:
            reasons = {
                f.title: f.verification.get("reason")
                for f in session.scalars(select(Finding).where(Finding.run_id == run_id))
            }
            verifier = session.scalar(
                select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "verifier")
            )
        assert set(reasons.values()) >= {"over the spending cap"}
        assert verifier is not None
        assert verifier.status.value == "partial"
        assert verifier.selection_reason.endswith(f"2 not verified: {OVER_CAP}")

    def test_merging_falls_back_to_code_at_the_cap(self, client: TestClient, h: Harness) -> None:
        _, run_id = _add(client, h)
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.config = {**run.config, "cost_cap": 0.0001}
        overlapping = [
            FindingData(
                n,
                "a.py",
                "RIGHT",
                1,
                2,
                True,
                f"fp{n}",
                ("x",),
                "security",
                Severity.HIGH,
                f"t{n}",
                "",
                "",
            )
            for n in (1, 2)
        ]
        before = len(h.anthropic.requests)
        clusters, record = plan_clusters(h.services, run_id, overlapping)
        assert len(h.anthropic.requests) == before
        assert clusters == []
        assert record["error"] == f"overlapping findings were not compared: {OVER_CAP}"
