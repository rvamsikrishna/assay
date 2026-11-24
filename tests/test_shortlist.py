"""The shortlist: findings you pick for your review while reading them (pipeline.drafts)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import DraftComment, Finding, PullRequest, Severity
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline.analysis import queue_analysis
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


def _analysed(client: TestClient, h: Harness) -> int:
    pr_id = int(client.post("/api/prs", json={"urls": [h.url]}).json()["added"][0]["pr_id"])
    _drain(h)
    return pr_id


def _findings(client: TestClient, pr_id: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = client.get(f"/api/prs/{pr_id}").json()["findings"]
    return result


def _drafts(client: TestClient, pr_id: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = client.get(f"/api/prs/{pr_id}").json()["drafts"]
    return result


def _shortlist(client: TestClient, finding_id: int, value: bool = True) -> None:
    response = client.put(f"/api/findings/{finding_id}/shortlist", json={"shortlisted": value})
    assert response.json() == {"id": finding_id, "shortlisted": value}


class TestShortlist:
    def test_a_shortlisted_finding_is_drafted_included(
        self, client: TestClient, h: Harness
    ) -> None:
        pr_id = _analysed(client, h)
        findings = _findings(client, pr_id)
        assert not any(f["shortlisted"] for f in findings)
        picked = findings[0]
        _shortlist(client, picked["id"])
        assert client.post(f"/api/prs/{pr_id}/review/generate").json() == {"queued": True}
        _drain(h)
        drafts = _drafts(client, pr_id)
        by_finding = {d["source_finding_id"]: d for d in drafts if d["source_finding_id"]}
        assert by_finding[picked["id"]]["state"] == "selected"
        assert {d["state"] for f, d in by_finding.items() if f != picked["id"]} == {"draft"}
        # The writer's own remarks still come with a full generation.
        assert any(d["origin"] == "review_generation" for d in drafts)

    def test_only_the_shortlist_is_written(self, client: TestClient, h: Harness) -> None:
        pr_id = _analysed(client, h)
        assert client.post(f"/api/prs/{pr_id}/review/generate?shortlist=true").status_code == 409
        picked = _findings(client, pr_id)[0]
        _shortlist(client, picked["id"])
        assert client.post(f"/api/prs/{pr_id}/review/generate?shortlist=true").status_code == 200
        _drain(h)
        drafts = _drafts(client, pr_id)
        assert [(d["source_finding_id"], d["state"]) for d in drafts] == [
            (picked["id"], "selected")
        ]

    def test_writing_the_shortlist_keeps_the_other_drafts(
        self, client: TestClient, h: Harness
    ) -> None:
        pr_id = _analysed(client, h)
        client.post(f"/api/prs/{pr_id}/review/generate")
        _drain(h)
        before = {d["id"] for d in _drafts(client, pr_id)}
        picked = _findings(client, pr_id)[0]
        _shortlist(client, picked["id"])
        # Its draft is included at once; writing the shortlist again leaves every draft alone.
        assert {
            d["state"] for d in _drafts(client, pr_id) if d["source_finding_id"] == picked["id"]
        } == {"selected"}
        client.post(f"/api/prs/{pr_id}/review/generate?shortlist=true")
        _drain(h)
        assert {d["id"] for d in _drafts(client, pr_id)} == before

    def test_the_shortlist_wins_over_the_strictness(self, client: TestClient, h: Harness) -> None:
        pr_id = _analysed(client, h)
        repo_id = client.get(f"/api/prs/{pr_id}").json()["repo_id"]
        client.put(f"/api/repos/{repo_id}", json={"strictness": "relaxed"})
        with session_scope(h.sessions) as session:
            finding = session.scalars(select(Finding).where(Finding.pr_id == pr_id)).first()
            assert finding is not None
            finding.severity = Severity.NIT
            nit_id = finding.id
        _shortlist(client, nit_id)
        client.post(f"/api/prs/{pr_id}/review/generate")
        _drain(h)
        drafted = {d["source_finding_id"] for d in _drafts(client, pr_id)}
        assert nit_id in drafted

    def test_a_draft_and_its_finding_stay_in_step(self, client: TestClient, h: Harness) -> None:
        pr_id = _analysed(client, h)
        client.post(f"/api/prs/{pr_id}/review/generate")
        _drain(h)
        draft = next(d for d in _drafts(client, pr_id) if d["source_finding_id"])
        finding_id = draft["source_finding_id"]

        def shortlisted() -> bool:
            return bool(
                next(f for f in _findings(client, pr_id) if f["id"] == finding_id)["shortlisted"]
            )

        client.patch(f"/api/drafts/{draft['id']}", json={"state": "selected"})
        assert shortlisted()
        client.patch(f"/api/drafts/{draft['id']}", json={"state": "draft"})
        assert not shortlisted()
        _shortlist(client, finding_id)
        assert (
            next(d for d in _drafts(client, pr_id) if d["id"] == draft["id"])["state"] == "selected"
        )
        _shortlist(client, finding_id, False)
        assert next(d for d in _drafts(client, pr_id) if d["id"] == draft["id"])["state"] == "draft"
        # Discarding is not dropping the pick.
        _shortlist(client, finding_id)
        client.patch(f"/api/drafts/{draft['id']}", json={"state": "discarded"})
        assert shortlisted()
        assert (
            client.put("/api/findings/999/shortlist", json={"shortlisted": True}).status_code == 404
        )

    def test_the_pick_survives_a_re_analysis(self, client: TestClient, h: Harness) -> None:
        pr_id = _analysed(client, h)
        picked = _findings(client, pr_id)[0]
        _shortlist(client, picked["id"])
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            queue_analysis(session, h.services, pr, full=True)
        _drain(h)
        after = _findings(client, pr_id)
        same = [f for f in after if f["title"] == picked["title"]]
        assert same
        assert same[0]["id"] != picked["id"]
        assert same[0]["shortlisted"] is True
        with h.sessions() as session:
            assert session.scalars(select(DraftComment)).all() == []
