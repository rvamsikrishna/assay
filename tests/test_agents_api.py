"""Phase 3 step 4: managing agents over the API, and what edits do to the next analysis."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from prwb.db.engine import session_scope
from prwb.db.models import AgentRun, Finding, Repo
from prwb.jobs import DEFAULT_HANDLERS, claim_next, run_job
from prwb.review.agents import AGENT_TEMPLATE, DEFAULTS_BY_SLUG
from prwb.web.app import create_app
from prwb.web.security import SecurityConfig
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
    return TestClient(app, headers={"x-prwb-token": TOKEN, "origin": ORIGIN})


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
    def test_disable_and_scope(self, client: TestClient, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            session.add(Repo(owner="acme", name="other", remote_url="x", mirror_path="y"))
        repo_id = client.get("/api/repos").json()[0]["id"]
        patched = client.patch("/api/agents/design", json={"enabled": False, "repo_ids": [repo_id]})
        assert (patched.json()["enabled"], patched.json()["repo_ids"]) == (False, [repo_id])
        bad = client.patch("/api/agents/design", json={"repo_ids": [999]})
        assert (bad.status_code, bad.json()["detail"]) == (422, "Unknown repository id: 999.")

    @pytest.mark.parametrize(
        ("slug", "body", "message"),
        [
            ("security", {"enabled": False}, "Security runs on every PR and cannot be disabled."),
            (
                "correctness",
                {"repo_ids": [1]},
                "Correctness runs on every PR and cannot be limited to repositories.",
            ),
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
