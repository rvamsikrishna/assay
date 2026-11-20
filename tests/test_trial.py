"""Phase 3 step 5: trying an edited prompt on a past PR."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import Agent, AgentTrial, AgentVersion, LlmCall
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline.trial import compare, run_trial
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness, security_findings
from tests.llm_fake import Reply

TOKEN = "test-session-token"
ORIGIN = "http://testserver"


def _item(title: str, start: int, end: int, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "title": title,
        "category": "security",
        "severity": "high",
        "path": "a.py",
        "side": "RIGHT",
        "start_line": start,
        "end_line": end,
        "anchored": True,
        "why_it_matters": "",
        "fingerprint": f"fp-{title}",
    }
    values.update(overrides)
    return values


class TestCompare:
    def test_pairs_by_quote_then_by_lines(self) -> None:
        before = [
            _item("Same", 1, 1),
            _item("Reworded", 5, 6, fingerprint="q5"),
            _item("Moved quote", 10, 12),
            _item("Gone", 20, 20),
        ]
        after = [
            _item("Same", 1, 1),
            _item("Reworded now", 5, 6, fingerprint="q5", severity="medium"),
            # Different quote, overlapping lines, same heading: the same finding, retitled.
            _item("Moved quote, retitled", 11, 11, fingerprint="other"),
            # Overlapping lines but another heading: a new finding.
            _item("New", 20, 20, category="tests", fingerprint="new"),
        ]
        result = compare(before, after)
        assert [i["title"] for i in result["unchanged"]] == ["Same"]
        assert [c["differences"] for c in result["changed"]] == [
            ["severity: high → medium", "title: Reworded → Reworded now"],
            ["title: Moved quote → Moved quote, retitled"],
        ]
        assert [i["title"] for i in result["appeared"]] == ["New"]
        assert [i["title"] for i in result["disappeared"]] == ["Gone"]

    def test_unanchored_findings_only_pair_by_quote(self) -> None:
        before = [_item("A", 1, 1, start_line=None, end_line=None)]
        after = [_item("B", 1, 1, start_line=None, end_line=None, fingerprint="x")]
        result = compare(before, after)
        assert (len(result["appeared"]), len(result["disappeared"])) == (1, 1)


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


def _analyse(client: TestClient, h: Harness) -> int:
    response = client.post("/api/prs", json={"urls": [h.url]})
    _drain(h)
    return int(response.json()["added"][0]["pr_id"])


def _edited_security_reply() -> Reply:
    """The edited prompt: the injection rated lower, the token not raised, a new remark."""
    sql, _token = security_findings()
    count = {
        **sql,
        "title": "Unbounded count query",
        "severity": "low",
        "start_line": 11,
        "end_line": 11,
        "quote": 'return db.execute("SELECT count(*) FROM orders")',
        "suggested_fix": None,
    }
    findings = [{**sql, "severity": "medium"}, count]
    return Reply.json(
        {"findings": findings, "files_examined": ["api.py"], "categories_checked": ["security"]}
    )


class TestTrials:
    def test_try_an_edit_and_see_the_difference(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(client, h)
        listing = client.get("/api/agents/security/trials").json()
        assert listing["trials"] == []
        assert listing["prs"] == [{"id": pr_id, "label": "acme/shop#1 Sortable orders"}]

        h.scenario.agent_replies["security"] = _edited_security_reply()
        before = len(h.anthropic.requests)
        started = client.post(
            "/api/agents/security/trials", json={"pr_id": pr_id, "prompt": "Rate SQL lower."}
        )
        assert started.status_code == 200
        assert started.json()["status"] == "queued"
        _drain(h)

        # One call, with the unsaved prompt, and the PR's pack.
        (request,) = h.anthropic.requests[before:]
        assert "<focus>\nRate SQL lower.\n</focus>" in request["system"][1]["text"]
        assert request["system"][0] == h.agent_requests()["security"]["system"][0]

        (trial,) = client.get("/api/agents/security/trials").json()["trials"]
        assert (trial["status"], trial["error"], trial["prompt"]) == (
            "done",
            None,
            "Rate SQL lower.",
        )
        assert trial["cost_usd"] > 0
        result = trial["result"]
        assert (result["baseline_ran"], result["baseline_version"], result["dropped"]) == (
            True,
            1,
            0,
        )
        (changed,) = result["changed"]
        assert changed["differences"] == ["severity: high → medium"]
        assert changed["after"]["start_line"] == 6
        assert [i["title"] for i in result["appeared"]] == ["Unbounded count query"]
        assert [i["title"] for i in result["disappeared"]] == ["Hard-coded GitHub token"]
        assert result["unchanged"] == []

        with h.sessions() as session:
            call = session.scalar(select(LlmCall).where(LlmCall.purpose == "trial:security"))
            assert call is not None
            assert call.run_id is None
            # Nothing was saved: the agent is still on version 1.
            agent = session.scalar(select(Agent).where(Agent.slug == "security"))
            assert agent is not None
            assert agent.current_version == 1

    def test_agent_that_did_not_run_has_an_empty_baseline(
        self, client: TestClient, h: Harness
    ) -> None:
        pr_id = _analyse(client, h)
        h.scenario.agent_replies["design"] = Reply.json(
            {
                "findings": [
                    {
                        **security_findings()[0],
                        "category": "design",
                        "title": "Query built in the handler",
                    }
                ],
                "files_examined": ["api.py"],
                "categories_checked": ["design"],
            }
        )
        client.post("/api/agents/design/trials", json={"pr_id": pr_id, "prompt": "Look."})
        _drain(h)
        (trial,) = client.get("/api/agents/design/trials").json()["trials"]
        assert trial["result"]["baseline_ran"] is False
        assert [i["title"] for i in trial["result"]["appeared"]] == ["Query built in the handler"]

    @pytest.mark.parametrize(
        ("reply", "error"),
        [
            (Reply.error(400, "invalid_request_error"), "BadRequestError"),
            (
                Reply(blocks=[], stop_reason="refusal", stop_details={"type": "refusal"}),
                "the model declined",
            ),
            (Reply.json({"findings": "nope"}), "the response did not match the schema"),
        ],
    )
    def test_failures_are_recorded(
        self, client: TestClient, h: Harness, reply: Reply, error: str
    ) -> None:
        pr_id = _analyse(client, h)
        h.scenario.agent_replies["security"] = reply
        client.post("/api/agents/security/trials", json={"pr_id": pr_id, "prompt": "x y z"})
        _drain(h)
        (trial,) = client.get("/api/agents/security/trials").json()["trials"]
        assert trial["status"] == "failed"
        assert error in trial["error"]

    def test_refusals_before_starting(self, client: TestClient, h: Harness) -> None:
        empty = client.post("/api/agents/security/trials", json={"pr_id": 1, "prompt": "x"})
        assert empty.status_code == 404
        response = client.post("/api/prs", json={"urls": [h.url]})
        pr_id = int(response.json()["added"][0]["pr_id"])
        # Queued but not analysed yet: nothing to compare with.
        not_yet = client.post("/api/agents/security/trials", json={"pr_id": pr_id, "prompt": "x"})
        assert (not_yet.status_code, not_yet.json()["detail"]) == (
            422,
            "That PR has no finished assessment to compare with.",
        )
        _drain(h)
        blank = client.post("/api/agents/security/trials", json={"pr_id": pr_id, "prompt": " "})
        assert blank.json()["detail"] == "The prompt cannot be empty."
        assert (
            client.post(
                "/api/agents/nobody/trials", json={"pr_id": pr_id, "prompt": "x"}
            ).status_code
            == 404
        )

    def test_an_agent_deleted_before_the_trial_runs(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(client, h)
        slug = client.post(
            "/api/agents",
            json={"name": "Temp", "categories": ["tests"], "prompt": "Look."},
        ).json()["slug"]
        trial_id = client.post(
            f"/api/agents/{slug}/trials", json={"pr_id": pr_id, "prompt": "Look harder."}
        ).json()["id"]
        with session_scope(h.sessions) as session:
            agent = session.scalar(select(Agent).where(Agent.slug == slug))
            assert agent is not None
            for version in session.scalars(
                select(AgentVersion).where(AgentVersion.agent_id == agent.id)
            ):
                session.delete(version)
            session.flush()
            session.delete(agent)
        run_trial(h.services, trial_id)
        with h.sessions() as session:
            trial = session.get(AgentTrial, trial_id)
            assert trial is not None
            assert (trial.status, trial.error) == ("failed", "the agent no longer exists")
        # A finished trial is not run again.
        before = len(h.anthropic.requests)
        run_trial(h.services, trial_id)
        assert len(h.anthropic.requests) == before
