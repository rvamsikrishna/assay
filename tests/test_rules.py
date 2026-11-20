from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import (
    DismissalRule,
    Finding,
    FindingState,
    Job,
    JobStatus,
    PullRequest,
    Repo,
    Severity,
)
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import ANALYSE_JOB, get_or_create_pr, queue_analysis, run_analysis
from assay.rules import RuleError, check_rule, describe, matches, stage_rules
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import MERGED_SQL_TITLE, Harness

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture
def client(h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=None)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


def _analyse(h: Harness) -> tuple[int, int]:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr, full=True).id
        pr_id = pr.id
    run_analysis(h.services, run_id)
    with session_scope(h.sessions) as session:
        for job in session.scalars(select(Job).where(Job.type == ANALYSE_JOB)):
            job.status = JobStatus.DONE
    return pr_id, run_id


def _findings(h: Harness, run_id: int) -> dict[str, Finding]:
    with h.sessions() as session:
        rows = list(session.scalars(select(Finding).where(Finding.run_id == run_id)))
        for row in rows:
            session.expunge(row)
        return {f.title: f for f in rows}


def _finding(**overrides: Any) -> Finding:
    values: dict[str, Any] = {
        "category": "maintainability",
        "severity": Severity.LOW,
        "title": "Magic number in retry loop",
        "why_it_matters": "Hard to tune.",
        "detail": "Use a named constant.",
        "path": "app/legacy/retry.py",
        **overrides,
    }
    return Finding(**values)


class TestMatching:
    def test_each_narrowing(self) -> None:
        rule = DismissalRule(repo_id=1, category="maintainability", enabled=True)
        assert matches(rule, _finding(), 1)
        assert not matches(rule, _finding(), 2)  # another repository
        assert not matches(rule, _finding(category="security"), 1)
        rule.path_glob = "app/legacy/*"
        assert matches(rule, _finding(), 1)
        assert not matches(rule, _finding(path="app/new.py"), 1)
        assert not matches(rule, _finding(path=None), 1)
        rule.pattern = "MAGIC number"
        assert matches(rule, _finding(), 1)
        assert not matches(rule, _finding(title="Long function"), 1)
        rule.enabled = False
        assert not matches(rule, _finding(), 1)

    def test_every_repository(self) -> None:
        rule = DismissalRule(repo_id=None, pattern="named constant", enabled=True)
        assert matches(rule, _finding(), 7)

    def test_a_rule_must_narrow(self) -> None:
        with pytest.raises(RuleError, match="cannot hide everything"):
            check_rule(None, " ", None)
        with pytest.raises(RuleError, match="unknown category"):
            check_rule("style", None, None)
        with pytest.raises(RuleError, match="under 500"):
            check_rule(None, "x" * 501, None)
        check_rule(None, None, "magic")

    def test_described_in_words(self) -> None:
        rule = DismissalRule(category="maintainability", path_glob="legacy/*", pattern="magic")
        rule.repo = Repo(owner="acme", name="shop")
        assert describe(rule) == (
            'Maintainability findings in legacy/* mentioning "magic" in acme/shop'
        )
        assert describe(DismissalRule(pattern="x")) == 'findings mentioning "x" in every repository'


class TestInTheAnalysis:
    def _rule(self, h: Harness, pr_id: int, **values: Any) -> int:
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            rule = DismissalRule(repo_id=pr.repo_id, **values)
            session.add(rule)
            session.flush()
            return rule.id

    def test_low_findings_are_hidden_before_verification(self, h: Harness) -> None:
        pr_id, _first = _analyse(h)
        rule_id = self._rule(h, pr_id, pattern="does not exist")  # the invented finding's quote
        rule_id = self._rule(h, pr_id, category="maintainability")
        _pr, second = _analyse(h)
        invented = _findings(h, second)["Invented problem"]
        assert invented.state is FindingState.SUPPRESSED
        assert invented.rule_id == rule_id
        assert invented.verification.get("status") == "not_run"
        with h.sessions() as session:
            rule = session.get(DismissalRule, rule_id)
            assert rule is not None
            assert (rule.hits, rule.last_hit_at is not None) == (1, True)
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            # Not counted: only the open findings are.
            assert "low" not in pr.severity_counts

    def test_a_confirmed_high_finding_is_never_hidden(self, h: Harness) -> None:
        pr_id, _first = _analyse(h)
        rule_id = self._rule(h, pr_id, category="security")
        _pr, second = _analyse(h)
        findings = _findings(h, second)
        sql = findings[MERGED_SQL_TITLE]
        assert sql.verification["status"] == "confirmed"
        assert sql.state is FindingState.OPEN
        assert sql.rule_id == rule_id  # matched, and shown because it was confirmed

    def test_an_unconfirmed_high_finding_is_hidden_after_verification(self, h: Harness) -> None:
        h.scenario.verifications = {"sql": {"status": "plausible", "severity": "high"}}
        pr_id, _first = _analyse(h)
        self._rule(h, pr_id, pattern="sort")
        _pr, second = _analyse(h)
        sql = _findings(h, second)[MERGED_SQL_TITLE]
        assert sql.verification["status"] == "plausible"
        assert sql.state is FindingState.SUPPRESSED

    def test_the_stage_starts_afresh_on_resume(self, h: Harness) -> None:
        pr_id, _first = _analyse(h)
        rule_id = self._rule(h, pr_id, category="maintainability")
        _pr, second = _analyse(h)
        with session_scope(h.sessions) as session:
            session.get(DismissalRule, rule_id).enabled = False  # type: ignore[union-attr]
        stage_rules(h.services, second)
        invented = _findings(h, second)["Invented problem"]
        assert (invented.state, invented.rule_id) == (FindingState.OPEN, None)


class TestApi:
    def test_make_list_change_and_delete(self, client: TestClient, h: Harness) -> None:
        pr_id, run_id = _analyse(h)
        invented = _findings(h, run_id)["Invented problem"]
        made = client.post(
            f"/api/findings/{invented.id}/rule",
            json={"path_glob": " api.py ", "reason": "We know."},
        ).json()
        assert made["category"] == "maintainability"
        assert made["path_glob"] == "api.py"
        assert made["repo"] == "acme/shop"
        assert made["example_title"] == "Invented problem"
        assert made["description"] == "Maintainability findings in api.py in acme/shop"
        assert _findings(h, run_id)["Invented problem"].state is FindingState.DISMISSED

        everywhere = client.post(
            f"/api/findings/{invented.id}/rule",
            json={"all_repos": True, "same_category": False, "pattern": "keyerror"},
        ).json()
        assert everywhere["repo"] is None
        refused = client.post(f"/api/findings/{invented.id}/rule", json={"same_category": False})
        assert refused.status_code == 422
        assert client.post("/api/findings/999/rule", json={}).status_code == 404

        assert [r["id"] for r in client.get("/api/rules").json()] == [made["id"], everywhere["id"]]
        changed = client.patch(
            f"/api/rules/{made['id']}", json={"enabled": False, "pattern": "x", "reason": "r"}
        ).json()
        assert (changed["enabled"], changed["pattern"], changed["reason"]) == (False, "x", "r")
        cleared = client.patch(f"/api/rules/{everywhere['id']}", json={"pattern": " "})
        assert cleared.status_code == 422  # nothing left to narrow it
        assert client.patch("/api/rules/999", json={}).status_code == 404

        _pr, second = _analyse(h)
        shown = client.get(f"/api/prs/{pr_id}").json()
        states = {f["title"]: f["state"] for f in shown["findings"]}
        # The finding the rule was made from stays dismissed; the rule hides another.
        assert states["Invented problem"] == "dismissed"
        hidden = [f for f in shown["findings"] if f["state"] == "suppressed"]
        assert [f["title"] for f in hidden] == ["Missing sort parameter raises KeyError"]
        assert hidden[0]["rule"]["description"] == (
            'findings mentioning "keyerror" in every repository'
        )

        assert client.delete(f"/api/rules/{everywhere['id']}").json() == {
            "deleted": everywhere["id"]
        }
        assert all(f.rule_id is None for f in _findings(h, second).values())
        assert client.delete("/api/rules/999").status_code == 404
        # A hidden finding can be shown anyway.
        hidden_id = hidden[0]["id"]
        assert client.post(f"/api/findings/{hidden_id}", json={"state": "open"}).is_success
