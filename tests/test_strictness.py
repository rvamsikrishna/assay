"""Phase 3 step 6a: strictness per repository, a display threshold."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.models import ConfidenceTier, DraftComment, Severity
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.review.strictness import LEVELS, strictness, writer_note
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import MERGED_SQL_TITLE, Harness

TOKEN = "test-session-token"
ORIGIN = "http://testserver"


class TestLevels:
    @pytest.mark.parametrize(
        ("name", "severity", "confidence", "shown", "drafted"),
        [
            ("strict", Severity.NIT, ConfidenceTier.SPECULATIVE, True, True),
            ("standard", Severity.NIT, ConfidenceTier.CONFIRMED, False, False),
            ("standard", Severity.LOW, ConfidenceTier.SPECULATIVE, True, True),
            ("relaxed", Severity.LOW, ConfidenceTier.CONFIRMED, False, False),
            ("relaxed", Severity.HIGH, ConfidenceTier.SPECULATIVE, False, False),
            ("relaxed", Severity.MEDIUM, ConfidenceTier.LIKELY, True, True),
        ],
    )
    def test_thresholds(
        self,
        name: str,
        severity: Severity,
        confidence: ConfidenceTier,
        shown: bool,
        drafted: bool,
    ) -> None:
        level = LEVELS[name]
        assert level.shows(severity, confidence) is shown
        assert level.drafts(severity, confidence) is drafted

    def test_unknown_names_read_as_strict(self) -> None:
        assert strictness("normal").name == "strict"
        assert strictness(None).name == "strict"

    def test_writer_notes(self) -> None:
        assert writer_note(LEVELS["strict"]) == ""
        assert "never nit" in writer_note(LEVELS["standard"])
        assert "do not add extra remarks" in writer_note(LEVELS["relaxed"])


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


def _set(client: TestClient, repo_id: int, level: str) -> Any:
    return client.put(f"/api/repos/{repo_id}", json={"strictness": level})


class TestRepository:
    def test_default_levels_and_change(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(client, h)
        repo_id = client.get(f"/api/prs/{pr_id}").json()["repo_id"]
        repo = client.get(f"/api/repos/{repo_id}").json()
        assert repo["strictness"] == "strict"
        assert [level["name"] for level in repo["strictness_levels"]] == [
            "strict",
            "standard",
            "relaxed",
        ]
        assert _set(client, repo_id, "relaxed").json()["strictness"] == "relaxed"
        # Instructions are left alone when only strictness changes, and the other way round.
        client.put(f"/api/repos/{repo_id}", json={"instructions": "Be brief."})
        repo = client.get(f"/api/repos/{repo_id}").json()
        assert (repo["strictness"], repo["instructions"]) == ("relaxed", "Be brief.")
        bad = _set(client, repo_id, "harsh")
        assert (bad.status_code, bad.json()["detail"]) == (422, "unknown strictness 'harsh'")

    def test_hidden_findings_are_flagged_not_removed(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(client, h)
        before = client.get(f"/api/prs/{pr_id}").json()
        _set(client, before["repo_id"], "relaxed")
        detail = client.get(f"/api/prs/{pr_id}").json()
        assert detail["strictness"]["name"] == "relaxed"
        hidden = {f["title"]: f["below_strictness"] for f in detail["findings"]}
        assert hidden == {
            MERGED_SQL_TITLE: False,
            "Missing sort parameter raises KeyError": False,
            "Invented problem": True,
            "GitHub token committed in config.py": False,
        }
        # A display threshold: the verdict and counts do not move.
        assert detail["pr"]["verdict"] == before["pr"]["verdict"]
        assert detail["pr"]["severity_counts"] == before["pr"]["severity_counts"]


class TestDrafts:
    def _generate(self, client: TestClient, h: Harness, level: str) -> list[DraftComment]:
        pr_id = _analyse(client, h)
        _set(client, client.get(f"/api/prs/{pr_id}").json()["repo_id"], level)
        client.post(f"/api/prs/{pr_id}/review/generate")
        _drain(h)
        with h.sessions() as session:
            return list(session.scalars(select(DraftComment)))

    def test_strict_drafts_everything(self, client: TestClient, h: Harness) -> None:
        drafts = self._generate(client, h, "strict")
        assert "nit: name the query." in [d.current_body for d in drafts]
        writer = h.anthropic.requests[-1]["messages"][0]["content"]
        assert writer.startswith("Findings to turn into comments (JSON):")

    def test_standard_drops_nits(self, client: TestClient, h: Harness) -> None:
        drafts = self._generate(client, h, "standard")
        bodies = [d.current_body for d in drafts]
        assert "nit: name the query." not in bodies
        assert "Comment: Invented problem" in bodies
        writer = h.anthropic.requests[-1]["messages"][0]["content"]
        assert writer.startswith("This repository's strictness: extra remarks must be severity low")

    def test_relaxed_drafts_only_what_it_shows(self, client: TestClient, h: Harness) -> None:
        drafts = self._generate(client, h, "relaxed")
        bodies = [d.current_body for d in drafts]
        assert "Comment: Invented problem" not in bodies
        assert f"Comment: {MERGED_SQL_TITLE}" in bodies
        assert all(d.severity is not None and d.severity.rank >= 2 for d in drafts)
