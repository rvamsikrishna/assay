"""Reviewing test and spec files is a choice per repository, off unless turned on."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.app_settings import reviews_test_files, save_reviews_test_files
from assay.db.engine import session_scope
from assay.db.models import AgentRun, AnalysisRun
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.common import TEST_FILE_SKIPPED
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness, Scenario

TESTS = {
    "tests/test_api.py": "def test_handler():\n    assert True\n",
    "web/cart.spec.ts": "it('adds', () => expect(1).toBe(1));\n",
}


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path, Scenario(head_files=TESTS))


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
        run_id = queue_analysis(session, h.services, pr, full=True).id
    run_analysis(h.services, run_id)
    return run_id


def _pack(h: Harness) -> str:
    text: str = h.agent_requests()["security"]["system"][0]["text"]
    return text


def _skipped(h: Harness, run_id: int) -> dict[str, str]:
    with h.sessions() as session:
        row = session.scalars(
            select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "security")
        ).one()
        return {s["path"]: s["reason"] for s in row.files_skipped}


class TestSetting:
    def test_off_unless_turned_on(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            assert reviews_test_files(session, repo_id) is False
            assert save_reviews_test_files(session, repo_id, True) is True
            assert reviews_test_files(session, repo_id) is True
            save_reviews_test_files(session, repo_id, False)
            assert reviews_test_files(session, repo_id) is False

    def test_through_the_api(self, h: Harness) -> None:
        client = _client(h)
        repo_id = _repo_id(h)
        assert client.get(f"/api/repos/{repo_id}").json()["test_files"] is False
        saved = client.put(f"/api/repos/{repo_id}", json={"test_files": True}).json()
        assert saved["test_files"] is True
        assert client.get(f"/api/repos/{repo_id}").json()["test_files"] is True


class TestRuns:
    def test_test_files_are_listed_but_not_sent(self, h: Harness) -> None:
        run_id = _analyse(h)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.config["review_tests"] is False
        pack = _pack(h)
        # Listed, so reviewers know tests changed, but their code stays out.
        for path in TESTS:
            assert f"- {path} (added, " in pack
            assert f"[not reviewed: {TEST_FILE_SKIPPED}]" in pack
            assert f"### {path} (added" not in pack
        assert "### api.py (" in pack
        skipped = _skipped(h, run_id)
        assert {p: skipped[p] for p in TESTS} == dict.fromkeys(TESTS, TEST_FILE_SKIPPED)
        # Findings checked together are sent the reviewers' pack, so they read its cache entry;
        # it leaves the test files out like the reviewers' does.
        together = [
            r
            for r in h.anthropic.requests
            if "checks" in r["output_config"]["format"]["schema"]["properties"]
        ]
        assert together
        assert {r["system"][0]["text"] for r in together} == {pack}

    def test_reviewers_are_told_what_not_to_report(self, h: Harness) -> None:
        _analyse(h)
        pack = _pack(h)
        assert "Do not report:\n- problems already in the code before this PR" in pack
        # A fixture's fake token is not a leaked secret.
        assert "made-up values in tests and fixtures (fake tokens" in pack

    def test_turned_on_they_are_reviewed(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            save_reviews_test_files(session, _repo_id(h), True)
        run_id = _analyse(h)
        pack = _pack(h)
        for path in TESTS:
            assert f"### {path} (added" in pack
        assert not set(TESTS) & set(_skipped(h, run_id))
