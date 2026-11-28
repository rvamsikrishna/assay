"""Screening findings before verification: yes-or-no answers from a model, routes from code."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, Finding, FindingState, LlmCall, Severity
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.common import load_run_view
from assay.pipeline.screening import (
    OPINION_REASON,
    SET_ASIDE_BASIS,
    screen_findings,
)
from tests.harness import MERGED_SQL_TITLE, Harness, Scenario
from tests.llm_fake import Reply

KEY_ERROR = "Missing sort parameter raises KeyError"


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _findings(h: Harness, run_id: int) -> dict[str, Finding]:
    with h.sessions() as session:
        rows = session.scalars(select(Finding).where(Finding.run_id == run_id))
        return {f.title: f for f in rows}


def _schemas(h: Harness) -> list[list[str]]:
    return [
        list(r["output_config"]["format"]["schema"]["properties"])
        for r in h.anthropic.requests
        if "output_config" in r
    ]


def _tool_checks(h: Harness) -> list[dict[str, Any]]:
    return [
        r
        for r in h.anthropic.requests
        if "tools" in r and r["system"][1]["text"].startswith("You check one finding")
    ]


class TestRoutes:
    def test_every_open_finding_is_screened_once_with_its_code(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _analyse(h)
        screens = [r for r in h.anthropic.requests if _is_screen(r)]
        assert len(screens) == 1
        assert screens[0]["model"] == "claude-haiku-5-5"
        text = screens[0]["messages"][0]["content"]
        assert f"] {KEY_ERROR}\nAt api.py:5-5" in text
        # Each line marked as changed by the PR or not, two lines around the finding's own.
        assert '*     5 |     sort = request.args["sort"]' in text
        assert "      4 | def list_orders(request):" in text
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.config["screened"] == 2
            purposes = list(session.scalars(select(LlmCall.purpose)))
        assert purposes.count("screen") == 1

    def test_an_opinion_is_capped_at_low_and_not_checked(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(screens={"KeyError": {"opinion_only": True}}))
        key_error = _findings(h, _analyse(h))[KEY_ERROR]
        assert key_error.severity is Severity.LOW
        assert key_error.verification["status"] == "not_run"
        assert key_error.verification["reason"] == OPINION_REASON
        assert key_error.verification["original_severity"] == "medium"
        assert key_error.confidence_basis.endswith(f"; not verified: {OPINION_REASON}")
        # It was the only medium finding: nothing is checked together.
        assert ["checks"] not in _schemas(h)

    def test_an_opinion_that_names_a_defect_is_kept(self, tmp_path: Path) -> None:
        answers = {"opinion_only": True, "concrete_defect": True}
        h = Harness(tmp_path, Scenario(screens={"KeyError": answers}))
        key_error = _findings(h, _analyse(h))[KEY_ERROR]
        assert key_error.severity is Severity.MEDIUM
        assert key_error.verification["method"] == "together"

    def test_a_high_finding_without_a_concrete_defect_is_checked_together(
        self, tmp_path: Path
    ) -> None:
        h = Harness(tmp_path, Scenario(screens={"SQL": {"concrete_defect": False}}))
        sql = _findings(h, _analyse(h))[MERGED_SQL_TITLE]
        assert sql.verification["method"] == "together"
        assert sql.verification["screen"]["route"] == "together"
        assert _tool_checks(h) == []

    def test_one_that_needs_an_unshown_input_is_checked_together(self, tmp_path: Path) -> None:
        answers = {"concrete_defect": True, "needs_unshown_input": True}
        h = Harness(tmp_path, Scenario(screens={"SQL": answers}))
        sql = _findings(h, _analyse(h))[MERGED_SQL_TITLE]
        assert sql.verification["method"] == "together"
        assert _tool_checks(h) == []

    def test_pre_existing_on_a_line_the_pr_changes_is_not_set_aside(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(screens={"KeyError": {"pre_existing": True}}))
        key_error = _findings(h, _analyse(h))[KEY_ERROR]
        # The model said pre-existing, but line 5 is added by the PR: the code disagrees.
        assert key_error.state is FindingState.OPEN
        assert key_error.verification["method"] == "together"

    def test_a_failed_screening_verifies_as_before(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(screen_reply=Reply.error(400, "invalid_request_error")))
        findings = _findings(h, _analyse(h))
        assert findings[MERGED_SQL_TITLE].verification["status"] == "confirmed"
        assert "screen" not in findings[MERGED_SQL_TITLE].verification
        assert findings[KEY_ERROR].verification["method"] == "together"
        assert _tool_checks(h)


class TestSetAside:
    def _move_to_unchanged_line(self, h: Harness, run_id: int, severity: Severity) -> int:
        """The KeyError finding, back to unverified and about line 1, which the PR leaves."""
        with session_scope(h.sessions) as session:
            finding = session.scalars(
                select(Finding).where(Finding.run_id == run_id, Finding.title == KEY_ERROR)
            ).one()
            finding.start_line = finding.end_line = 1
            finding.severity = severity
            finding.state = FindingState.OPEN
            finding.verification = {}
            return finding.id

    def _screen(self, h: Harness, run_id: int) -> None:
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            view = load_run_view(session, run)
        screen_findings(h.services, run_id, view)

    def test_a_problem_there_before_the_pr_is_set_aside(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(screens={"KeyError": {"pre_existing": True}}))
        run_id = _analyse(h)
        finding_id = self._move_to_unchanged_line(h, run_id, Severity.HIGH)
        self._screen(h, run_id)
        with h.sessions() as session:
            finding = session.get(Finding, finding_id)
            assert finding is not None
            # Kept and shown apart, like a refuted finding.
            assert finding.state is FindingState.REJECTED
            assert finding.confidence_basis == SET_ASIDE_BASIS
            assert finding.verification["status"] == "refuted"
            assert finding.verification["method"] == "screen"
            assert finding.verification["screen"]["route"] == "set_aside"

    def test_a_critical_finding_is_never_set_aside(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(screens={"KeyError": {"pre_existing": True}}))
        run_id = _analyse(h)
        finding_id = self._move_to_unchanged_line(h, run_id, Severity.CRITICAL)
        self._screen(h, run_id)
        with h.sessions() as session:
            finding = session.get(Finding, finding_id)
            assert finding is not None
            assert finding.state is FindingState.OPEN
            assert finding.verification["screen"]["route"] == "together"

    def test_a_screened_finding_is_not_asked_about_again(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _analyse(h)
        before = sum(1 for r in h.anthropic.requests if _is_screen(r))
        self._screen(h, run_id)
        assert sum(1 for r in h.anthropic.requests if _is_screen(r)) == before


def _is_screen(request: dict[str, Any]) -> bool:
    config: dict[str, Any] = request.get("output_config") or {}
    return "screens" in config.get("format", {}).get("schema", {}).get("properties", {})
