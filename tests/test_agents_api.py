"""Phase 3 step 4: managing agents over the API, and what edits do to the next analysis."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.agent_stats import comment_outcome
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    DraftComment,
    Finding,
    FindingState,
    PostedComment,
    PostedReview,
    ReviewEvent,
    Side,
)
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.review.agents import AGENT_TEMPLATE, DEFAULTS_BY_SLUG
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


def _analyse(client: TestClient, h: Harness) -> int:
    response = client.post("/api/prs", json={"urls": [h.url]})
    assert response.status_code == 200
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)
    return int(response.json()["added"][0]["pr_id"])


def _agents(client: TestClient) -> dict[str, dict[str, Any]]:
    return {a["slug"]: a for a in client.get("/api/agents").json()["agents"]}


class TestList:
    def test_built_ins_with_rules_and_template(self, client: TestClient) -> None:
        body = client.get("/api/agents").json()
        assert body["template"] == AGENT_TEMPLATE
        assert body["default_model"] == "claude-sonnet-5-5"
        assert "claude-opus-5-5" in body["models"]
        assert body["combined_model"] == "claude-sonnet-5-5"
        prices = body["input_prices"]
        assert prices["claude-opus-5-5"] == 2 * prices["claude-sonnet-5-5"]
        # The harness asks every agent on its own unless a test turns combining on.
        assert body["combines"] is False
        agents = {a["slug"]: a for a in body["agents"]}
        # Where an agent is asked together with others, on the combined model.
        assert agents["design"]["together_at"] == ["low", "medium"]
        assert agents["security"]["together_at"] == ["low"]
        # The database agent reads the schema too, so it is always asked on its own.
        assert agents["database"]["together_at"] == []
        assert body["categories"]["security"] == "Security risks"
        agents = {a["slug"]: a for a in body["agents"]}
        assert len(agents) == len(DEFAULTS_BY_SLUG)
        assert (agents["security"]["required"], agents["security"]["modified"]) == (True, False)
        assert agents["database"]["rules"][0] == "migrations files change"
        assert "the diff adds SQL" in agents["database"]["rules"]
        assert agents["database"]["extra_context"] == ["database_schema"]

    def test_detail(self, client: TestClient) -> None:
        detail = client.get("/api/agents/testing").json()
        assert detail["prompt"] == DEFAULTS_BY_SLUG["testing"].prompt
        assert detail["default_prompt"] == detail["prompt"]
        assert [(v["version"], v["origin"]) for v in detail["versions"]] == [(1, "default")]
        assert client.get("/api/agents/nobody").status_code == 404


class TestPrompts:
    def test_edit_creates_versions_and_reset_restores(self, client: TestClient) -> None:
        edited = client.post(
            "/api/agents/testing/prompt", json={"prompt": "  Look for flaky tests.  "}
        )
        assert edited.status_code == 200
        body = edited.json()
        assert (body["version"], body["prompt"], body["modified"]) == (
            2,
            "Look for flaky tests.",
            True,
        )
        # Saving the same text again is not a new version.
        same = client.post("/api/agents/testing/prompt", json={"prompt": "Look for flaky tests."})
        assert same.json()["version"] == 2
        reset = client.post("/api/agents/testing/reset").json()
        assert (reset["version"], reset["modified"]) == (3, False)
        assert [(v["version"], v["origin"]) for v in reset["versions"]] == [
            (3, "reset"),
            (2, "edited"),
            (1, "default"),
        ]

    def test_empty_prompt_is_refused(self, client: TestClient) -> None:
        response = client.post("/api/agents/testing/prompt", json={"prompt": "   "})
        assert (response.status_code, response.json()["detail"]) == (
            422,
            "The prompt cannot be empty.",
        )

    def test_the_next_analysis_uses_the_new_version(self, client: TestClient, h: Harness) -> None:
        client.post("/api/agents/security/prompt", json={"prompt": "Only look for SQL injection."})
        pr_id = _analyse(client, h)
        system = h.agent_requests()["security"]["system"][1]["text"]
        assert "<focus>\nOnly look for SQL injection.\n</focus>" in system
        with h.sessions() as session:
            security = session.scalar(select(AgentRun).where(AgentRun.agent_slug == "security"))
            assert security is not None
            assert security.agent_version == 2
            finding = session.scalar(
                select(Finding).where(Finding.pr_id == pr_id, Finding.title.contains("SQL"))
            )
            assert finding is not None
            assert {"agent": "security", "agent_version": 2} in finding.sources


class TestSettings:
    def test_disable(self, client: TestClient) -> None:
        patched = client.patch("/api/agents/design", json={"enabled": False})
        assert patched.json()["enabled"] is False
        assert "repo_ids" not in patched.json()

    @pytest.mark.parametrize(
        ("slug", "body", "message"),
        [
            ("security", {"enabled": False}, "Security runs on every PR and cannot be disabled."),
            (
                "design",
                {"categories": ["tests"]},
                "The headings and rules of a built-in agent are fixed.",
            ),
            ("design", {"model": "gpt-4"}, "Unknown model 'gpt-4'."),
            ("design", {"name": " "}, "The name must be 1 to 100 characters."),
            (
                "design",
                {"when_relevant": "x" * 501},
                "'When relevant' is longer than 500 characters.",
            ),
        ],
    )
    def test_refusals(
        self, client: TestClient, slug: str, body: dict[str, Any], message: str
    ) -> None:
        response = client.patch(f"/api/agents/{slug}", json=body)
        assert response.status_code == 422
        assert response.json()["detail"].startswith(message)

    def test_model_override_and_back(self, client: TestClient) -> None:
        assert (
            client.patch("/api/agents/design", json={"model": "claude-opus-5-5"}).json()["model"]
            == "claude-opus-5-5"
        )
        assert client.patch("/api/agents/design", json={"model": ""}).json()["model"] is None

    def test_every_agent_back_on_the_default_model(self, client: TestClient) -> None:
        for slug in ("design", "security"):
            client.patch(f"/api/agents/{slug}", json={"model": "claude-opus-5-5"})
        assert client.post("/api/agents/clear-models").json() == {"cleared": 2}
        assert {a["model"] for a in _agents(client).values()} == {None}
        assert client.post("/api/agents/clear-models").json() == {"cleared": 0}


class TestCustomAgents:
    def _create(self, client: TestClient, **overrides: Any) -> Any:
        body: dict[str, Any] = {
            "name": "Payments rules",
            "when_relevant": "Changes to money handling.",
            "categories": ["correctness", "security"],
            "prompt": "Look for amounts stored as floats.",
            "path_rules": [r"(^|/)payments?/", r"api\.py$"],
        }
        body.update(overrides)
        return client.post("/api/agents", json=body)

    def test_create_run_and_delete(self, client: TestClient, h: Harness) -> None:
        created = self._create(client).json()
        assert (created["slug"], created["built_in"], created["version"]) == (
            "payments-rules",
            False,
            1,
        )
        assert created["default_prompt"] is None
        assert created["rules"] == [
            r"a changed path matches (^|/)payments?/",
            r"a changed path matches api\.py$",
        ]
        assert created["versions"][0]["origin"] == "created"
        assert self._create(client).json()["slug"] == "payments-rules-2"

        _analyse(client, h)
        runs = {}
        with h.sessions() as session:
            for run in session.scalars(select(AgentRun)):
                runs[run.agent_slug] = run
        # The path rule matched api.py, so it ran as a required check.
        assert (runs["payments-rules"].selected_by, runs["payments-rules"].required) == (
            "rule",
            True,
        )
        assert (
            "(agent `payments-rules`)" in h.agent_requests()["payments-rules"]["system"][1]["text"]
        )

        assert client.delete("/api/agents/payments-rules").json() == {"deleted": "payments-rules"}
        assert "payments-rules" not in _agents(client)
        # Past results keep the agent's name as its slug.
        detail = client.get("/api/prs/1").json()
        assert any(a["slug"] == "payments-rules" for a in detail["agents"])

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"categories": ["style"]}, "Unknown heading: style."),
            ({"path_rules": ["("]}, "Path rule '(' is not a valid regular expression"),
            ({"prompt": ""}, "The prompt cannot be empty."),
            ({"name": ""}, "The name must be 1 to 100 characters."),
        ],
    )
    def test_refusals(self, client: TestClient, overrides: dict[str, Any], message: str) -> None:
        response = self._create(client, **overrides)
        assert response.status_code == 422
        assert response.json()["detail"].startswith(message)

    def test_built_ins_cannot_be_deleted_or_reset_to_nothing(self, client: TestClient) -> None:
        refused = client.delete("/api/agents/design")
        assert refused.json()["detail"] == "Built-in agents can be disabled but not deleted."
        custom = self._create(client).json()["slug"]
        reset = client.post(f"/api/agents/{custom}/reset")
        assert reset.json()["detail"] == "Only built-in agents have a default prompt to reset to."

    def test_custom_settings_can_change(self, client: TestClient) -> None:
        slug = self._create(client).json()["slug"]
        patched = client.patch(
            f"/api/agents/{slug}",
            json={"categories": ["tests"], "path_rules": [], "always_run": True},
        ).json()
        assert (patched["categories"], patched["rules"], patched["always_run"]) == (
            ["tests"],
            [],
            True,
        )


def _drain(h: Harness) -> None:
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


class TestStats:
    def test_rates_from_what_the_reviewer_did(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(client, h)
        findings = {f["title"]: f for f in client.get(f"/api/prs/{pr_id}").json()["findings"]}
        key_error = findings["Missing sort parameter raises KeyError"]
        assert (
            client.post(f"/api/findings/{key_error['id']}", json={"state": "dismissed"}).status_code
            == 200
        )
        assert client.post(f"/api/prs/{pr_id}/review/generate").status_code == 200
        _drain(h)

        agents = _agents(client)
        correctness = agents["correctness"]["stats"]
        # Raised: the merged injection, the KeyError and the invented one.
        assert {k: correctness[k] for k in ("raised", "drafted", "posted", "dismissed")} == {
            "raised": 3,
            "drafted": 2,
            "posted": 0,
            "dismissed": 1,
        }
        assert (correctness["rejected"], correctness["accept_rate"]) == (0, 0.667)
        # Nothing posted yet, so nothing addressed; the dismissal gave no reason.
        assert (correctness["addressed"], correctness["address_rate"]) == (0, None)
        assert correctness["cost_per_addressed"] is None
        assert correctness["dismissed_because"] == {}
        assert correctness["cost_usd"] > 0
        assert agents["design"]["stats"]["accept_rate"] is None

        # Re-analysing does not count the same PR twice.
        client.post(f"/api/prs/{pr_id}/analyse")
        _drain(h)
        assert _agents(client)["correctness"]["stats"]["raised"] == 3

    def test_hand_written_comments_no_finding_covers_are_misses(
        self, client: TestClient, h: Harness
    ) -> None:
        pr_id = _analyse(client, h)

        def comment(line: int, category: str | None) -> int:
            body = {"path": "api.py", "start_line": line, "end_line": line, "body": "Look here."}
            if category is not None:
                body["category"] = category
            return client.post(f"/api/prs/{pr_id}/drafts", json=body).status_code

        assert comment(11, "performance") == 200  # count_orders: no finding there
        assert comment(6, "security") == 200  # on the injection finding: not a miss
        assert comment(10, None) == 200  # no heading: not counted
        assert comment(11, "style") == 422

        body = client.get("/api/agents").json()
        assert body["misses"] == {"performance": 1}
        agents = {a["slug"]: a for a in body["agents"]}
        assert agents["performance"]["misses"] == {"performance": 1}
        assert agents["database"]["misses"] == {"performance": 1}
        assert agents["security"]["misses"] == {}


class TestPerPr:
    def test_add_and_remove_agents_then_re_analyse(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(client, h)
        detail = client.get(f"/api/prs/{pr_id}").json()
        adjustable = {a["slug"]: a["adjustable"] for a in detail["agents"]}
        assert adjustable["design"] is True
        assert (adjustable["security"], adjustable["secret-scan"], adjustable["verifier"]) == (
            False,
            False,
            False,
        )
        assert detail["pr"]["agent_overrides"] == {"add": [], "remove": []}

        saved = client.put(f"/api/prs/{pr_id}/agents", json={"add": ["design"], "remove": ["api"]})
        assert saved.json() == {"add": ["design"], "remove": ["api"]}
        client.post(f"/api/prs/{pr_id}/analyse")
        _drain(h)
        agents = {a["slug"]: a for a in client.get(f"/api/prs/{pr_id}").json()["agents"]}
        assert (agents["design"]["status"], agents["design"]["selected_by"]) == ("done", "user")
        assert agents["design"]["selection_reason"] == "added by you for this PR"
        assert agents["design"]["required"] is True
        assert (agents["api"]["status"], agents["api"]["selection_reason"]) == (
            "skipped",
            "removed by you for this PR",
        )

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ({"remove": ["security"]}, "security runs on every PR and cannot be removed."),
            ({"add": ["nobody"]}, "Unknown agent: nobody."),
            ({"add": ["design"], "remove": ["design"]}, "Cannot both add and remove: design."),
        ],
    )
    def test_refusals(
        self, client: TestClient, h: Harness, body: dict[str, Any], message: str
    ) -> None:
        pr_id = _analyse(client, h)
        response = client.put(f"/api/prs/{pr_id}/agents", json=body)
        assert (response.status_code, response.json()["detail"]) == (422, message)
        assert client.put("/api/prs/999/agents", json={}).status_code == 404


class TestDismissReason:
    def test_a_dismissal_keeps_its_reason_and_reopening_clears_it(
        self, client: TestClient, h: Harness
    ) -> None:
        pr_id = _analyse(client, h)
        finding = client.get(f"/api/prs/{pr_id}").json()["findings"][0]
        url = f"/api/findings/{finding['id']}"
        saved = client.post(url, json={"state": "dismissed", "reason": "not_worth_raising"})
        assert saved.json() == {"state": "dismissed", "reason": "not_worth_raising"}
        shown = {f["id"]: f for f in client.get(f"/api/prs/{pr_id}").json()["findings"]}
        assert shown[finding["id"]]["dismiss_reason"] == "not_worth_raising"
        assert client.post(url, json={"state": "open", "reason": "wrong"}).json() == {
            "state": "open",
            "reason": "",
        }
        assert client.post(url, json={"state": "dismissed", "reason": "boring"}).status_code == 422


class TestOutcomes:
    def test_posted_comments_count_as_addressed_or_pushed_back(
        self, client: TestClient, h: Harness
    ) -> None:
        pr_id = _analyse(client, h)
        assert client.post(f"/api/prs/{pr_id}/review/generate").status_code == 200
        _drain(h)
        with session_scope(h.sessions) as session:
            drafts = [
                d
                for d in session.scalars(select(DraftComment).where(DraftComment.pr_id == pr_id))
                if d.source_finding_id is not None
            ]
            assert len(drafts) >= 2
            review = PostedReview(
                pr_id=pr_id, head_sha=h.head_sha, event=ReviewEvent.COMMENT, github_review_id=1
            )
            session.add(review)
            session.flush()
            changed, accepted = drafts[0], drafts[1]
            for draft, extra in (
                (changed, {"anchored_lines_changed": True}),
                (accepted, {"settled": "reply_accepted"}),
            ):
                session.add(
                    PostedComment(
                        posted_review_id=review.id,
                        draft_id=draft.id,
                        path=draft.path or "api.py",
                        side=Side.RIGHT,
                        line=draft.end_line or 1,
                        body="x",
                        **extra,
                    )
                )
            finding = session.get(Finding, changed.source_finding_id)
            assert finding is not None
            agents = {str(s["agent"]) for s in finding.sources}
            dismissed = session.scalars(
                select(Finding).where(
                    Finding.pr_id == pr_id, Finding.id.not_in([d.source_finding_id for d in drafts])
                )
            ).first()
            if dismissed is not None:
                dismissed.state = FindingState.DISMISSED
                dismissed.dismiss_reason = "wrong"

        stats = {a["slug"]: a["stats"] for a in client.get("/api/agents").json()["agents"]}
        for agent in agents:
            assert stats[agent]["addressed"] >= 1
            assert stats[agent]["address_rate"] is not None
            assert stats[agent]["cost_per_addressed"] is not None
        assert sum(s["pushed_back"] for s in stats.values()) >= 1
        if dismissed is not None:
            assert any(s["dismissed_because"].get("wrong") for s in stats.values())


def test_comment_outcome() -> None:
    def comment(**values: object) -> PostedComment:
        return PostedComment(**values)

    assert comment_outcome(comment(anchored_lines_changed=True)) == "addressed"
    assert comment_outcome(comment(thread_resolved=True)) == "addressed"
    assert comment_outcome(comment(settled="reply_accepted")) == "pushed_back"
    assert comment_outcome(comment(reply_check={"verdict": "reply_holds"})) == "pushed_back"
    assert comment_outcome(comment(reply_check={"verdict": "comment_stands"})) == "waiting"
    assert comment_outcome(comment()) == "waiting"
