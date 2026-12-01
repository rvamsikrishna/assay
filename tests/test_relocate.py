"""Anchor fallbacks: findings whose quote is not in the file they name (pipeline/relocate.py)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, AnchorStatus, ConfidenceTier, Finding, LlmCall
from assay.git.diff_parse import DiffSide, parse_diff
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.common import LineReader, load_snapshot_view, local_mirror
from assay.pipeline.relocate import (
    MAX_RELOCATIONS,
    Lost,
    Recovery,
    anchor_snippet,
    clean_snippet,
    recover_anchors,
    relocate_across_files,
    relocate_other_side,
)
from assay.review.anchor import check_anchor
from assay.review.schema import RawFindingModel
from tests.harness import COUNT_QUOTE, Harness, Scenario
from tests.llm_fake import Reply

DIFF = parse_diff(
    "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n"
    " import os\n-x = 1\n+x = 2\n"
    "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1,2 +1,2 @@\n"
    " import os\n-retry(3)\n+retry(5)\n"
    "diff --git a/c.py b/c.py\n--- a/c.py\n+++ b/c.py\n@@ -1,2 +1,2 @@\n"
    " import os\n-shared_helper()\n+shared_helper(1)\n"
    "diff --git a/d.py b/d.py\n--- a/d.py\n+++ b/d.py\n@@ -1,2 +1,2 @@\n"
    " import os\n-shared_helper()\n+shared_helper(2)\n"
    "diff --git a/e.py b/e.py\n--- a/e.py\n+++ b/e.py\n@@ -1,2 +1,2 @@\n"
    " import os\n-y = 1\n+y = 2\n"
    "diff --git a/f.py b/f.py\n--- a/f.py\n+++ b/f.py\n@@ -1,2 +1,2 @@\n"
    " import os\n-z = 1\n+tie_breaker()\n"
    "diff --git a/.env b/.env\n--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n"
    "-PASSWORD=old\n+PASSWORD=only_in_the_secret_file\n"
)
FILES = {f.path: f for f in DIFF}
CONTENT = {
    # tie_breaker() is inside the diff only in f.py; outside_only() is outside it in both.
    (DiffSide.RIGHT, "e.py"): ["import os", "y = 2", "", "", "", "tie_breaker()", "outside_only()"],
    (DiffSide.RIGHT, "f.py"): ["import os", "tie_breaker()", "", "", "", "", "outside_only()"],
    (DiffSide.RIGHT, "a.py"): ["import os", "x = 2"],
    (DiffSide.LEFT, "a.py"): ["import os", "x = 1"],
    (DiffSide.RIGHT, "b.py"): ["import os", "retry(5)"],
    (DiffSide.LEFT, "b.py"): ["import os", "retry(3)"],
    (DiffSide.RIGHT, "c.py"): ["import os", "shared_helper(1)"],
    (DiffSide.LEFT, "c.py"): ["import os", "shared_helper()"],
    (DiffSide.RIGHT, "d.py"): ["import os", "shared_helper(2)"],
    (DiffSide.LEFT, "d.py"): ["import os", "shared_helper()"],
    (DiffSide.RIGHT, ".env"): ["PASSWORD=only_in_the_secret_file"],
    (DiffSide.LEFT, ".env"): ["PASSWORD=old"],
}
read_paths: list[str] = []


def _read(side: DiffSide, path: str) -> list[str] | None:
    read_paths.append(path)
    return CONTENT.get((side, path))


def _raw(quote: str, path: str = "a.py", **extra: Any) -> RawFindingModel:
    return RawFindingModel.model_validate(
        {
            "category": "correctness",
            "severity": "medium",
            "title": "A problem",
            "path": path,
            "side": "RIGHT",
            "start_line": 2,
            "end_line": 2,
            "quote": quote,
            **extra,
        }
    )


class TestAcrossFiles:
    def test_unique_hit_moves_the_finding(self) -> None:
        recovery = relocate_across_files(_raw("retry(5)"), FILES, _read)
        assert recovery is not None
        anchor = recovery.anchor
        assert (anchor.path, anchor.side, anchor.start_line, anchor.status, anchor.in_diff) == (
            "b.py",
            DiffSide.RIGHT,
            2,
            AnchorStatus.RELOCATED,
            True,
        )
        assert (recovery.method, recovery.quote) == ("cross_file", "retry(5)")
        assert recovery.basis.startswith("quoted code found in b.py at lines 2-2, not in a.py")

    def test_several_hits_inside_the_diff_decline(self) -> None:
        assert relocate_across_files(_raw("shared_helper()"), FILES, _read) is None

    def test_several_hits_outside_the_diff_decline(self) -> None:
        assert relocate_across_files(_raw("outside_only()"), FILES, _read) is None

    def test_the_one_hit_inside_the_diff_wins_a_tie(self) -> None:
        recovery = relocate_across_files(_raw("tie_breaker()"), FILES, _read)
        assert recovery is not None
        assert (recovery.anchor.path, recovery.anchor.start_line, recovery.anchor.in_diff) == (
            "f.py",
            2,
            True,
        )

    def test_old_side_hit(self) -> None:
        recovery = relocate_across_files(_raw("retry(3)"), FILES, _read)
        assert recovery is not None
        assert (recovery.anchor.path, recovery.anchor.side) == ("b.py", DiffSide.LEFT)
        assert "b.py (old version)" in recovery.basis

    def test_no_hit(self) -> None:
        assert relocate_across_files(_raw("nothing like this"), FILES, _read) is None

    def test_secret_files_are_never_read(self) -> None:
        read_paths.clear()
        assert relocate_across_files(_raw("only_in_the_secret_file"), FILES, _read) is None
        assert ".env" not in read_paths


class TestOtherSide:
    def test_deleted_lines_quoted_as_new(self) -> None:
        recovery = relocate_other_side(_raw("x = 1"), FILES, _read)
        assert recovery is not None
        anchor = recovery.anchor
        assert (anchor.path, anchor.side, anchor.start_line, anchor.status) == (
            "a.py",
            DiffSide.LEFT,
            2,
            AnchorStatus.RELOCATED,
        )
        assert recovery.method == "other_side"
        assert recovery.basis.startswith(
            "quoted code found in the old version of the same file at lines 2-2"
        )

    def test_added_lines_quoted_as_old(self) -> None:
        recovery = relocate_other_side(_raw("x = 2", side="LEFT"), FILES, _read)
        assert recovery is not None
        assert recovery.anchor.side is DiffSide.RIGHT
        assert "the new version of the same file" in recovery.basis

    def test_not_on_the_other_side(self) -> None:
        assert relocate_other_side(_raw("retry(5)"), FILES, _read) is None


class TestSnippet:
    def test_clean_snippet_strips_rendered_columns(self) -> None:
        rendered = "     1      1   import os\n            2 + retry(5)"
        assert clean_snippet(rendered) == "import os\nretry(5)"
        assert clean_snippet("retry(5)") == "retry(5)"

    def test_found_inside_the_diff(self) -> None:
        anchor = anchor_snippet(_raw("retry(7)", path="b.py"), "retry(5)", FILES, _read)
        assert anchor is not None
        assert (anchor.side, anchor.start_line, anchor.status) == (
            DiffSide.RIGHT,
            2,
            AnchorStatus.RELOCATED,
        )

    def test_deleted_code_is_found_on_the_old_side(self) -> None:
        anchor = anchor_snippet(_raw("retry(7)", path="b.py"), "retry(3)", FILES, _read)
        assert anchor is not None
        assert anchor.side is DiffSide.LEFT

    def test_not_found_or_empty(self) -> None:
        raw = _raw("retry(7)", path="b.py")
        assert anchor_snippet(raw, "retry(9)", FILES, _read) is None
        assert anchor_snippet(raw, "  \n", FILES, _read) is None


# --- through the pipeline ---------------------------------------------------------------------

NOTIFY = "def notify(order):\n    send_email(order.customer, 'shipped')\n"


def _agent(*findings: dict[str, Any]) -> Reply:
    return Reply.json(
        {
            "findings": list(findings),
            "files_examined": [],
            "categories_checked": ["maintainability"],
        }
    )


def _finding(title: str, path: str, quote: str, **extra: Any) -> dict[str, Any]:
    return {
        "category": "maintainability",
        "severity": "low",
        "title": title,
        "why_it_matters": "It matters.",
        "detail": "Details.",
        "assumptions": [],
        "suggested_fix": None,
        "path": path,
        "side": "RIGHT",
        "start_line": 2,
        "end_line": 2,
        "quote": quote,
        **extra,
    }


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


def _purposes(h: Harness, run_id: int) -> list[str]:
    with h.sessions() as session:
        return list(session.scalars(select(LlmCall.purpose).where(LlmCall.run_id == run_id)))


def _record(h: Harness, run_id: int) -> dict[str, Any]:
    with h.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        return dict(run.config["relocation"])


class TestPipeline:
    def test_cross_file_hit_moves_the_finding_and_keeps_its_fix(self, tmp_path: Path) -> None:
        moved = _finding(
            "Email sent inline",
            "api.py",
            "send_email(order.customer, 'shipped')",
            suggested_fix={"code": "    queue_email(order.customer, 'shipped')"},
        )
        h = Harness(
            tmp_path,
            Scenario(
                head_files={"notify.py": NOTIFY},
                agent_replies={"maintainability": _agent(moved)},
            ),
        )
        run_id = _analyse(h)
        finding = _findings(h, run_id)["Email sent inline"]
        assert (finding.path, finding.start_line, finding.anchor_status, finding.in_diff) == (
            "notify.py",
            2,
            AnchorStatus.RELOCATED,
            True,
        )
        assert finding.confidence_tier is not ConfidenceTier.SPECULATIVE
        assert finding.confidence_basis.startswith("quoted code found in notify.py")
        assert finding.evidence[0]["anchored_by"] == "cross_file"
        assert finding.evidence[0]["agent_path"] == "api.py"
        assert finding.suggested_fix == {
            "start_line": 2,
            "end_line": 2,
            "code": "    queue_email(order.customer, 'shipped')",
        }
        # No model call was needed for it; only the default invented finding was asked about.
        assert _purposes(h, run_id).count("relocate") == 1
        assert _record(h, run_id)["cross_file"] == 1

    def test_model_snippet_found_recovers_the_anchor(self, tmp_path: Path) -> None:
        # The model copies the line with the diff's columns; they are stripped before the check.
        rendered = f"{'':>6} {11:>6} +     {COUNT_QUOTE}"
        h = Harness(tmp_path, Scenario(relocations={"Invented": rendered}))
        run_id = _analyse(h)
        invented = _findings(h, run_id)["Invented problem"]
        assert (invented.path, invented.start_line, invented.anchor_status) == (
            "api.py",
            11,
            AnchorStatus.RELOCATED,
        )
        assert invented.confidence_tier is not ConfidenceTier.SPECULATIVE
        assert invented.confidence_basis.startswith("anchor recovered by a second model call")
        assert invented.evidence[0]["quote"] == f"    {COUNT_QUOTE}"
        assert invented.evidence[0]["agent_quote"] == "this code does not exist anywhere"
        assert invented.evidence[0]["anchored_by"] == "model"
        assert _record(h, run_id) == {
            "unanchored": 1,
            "other_side": 0,
            "cross_file": 0,
            "asked": 1,
            "recovered": 1,
            "not_asked": [],
        }

    def test_model_snippet_not_found_stays_unanchored(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(relocations={"Invented": "made up again"}))
        run_id = _analyse(h)
        invented = _findings(h, run_id)["Invented problem"]
        assert (invented.anchor_status, invented.confidence_tier) == (
            AnchorStatus.UNANCHORED,
            ConfidenceTier.SPECULATIVE,
        )
        assert invented.confidence_basis == "quoted code not found in the file; possibly invented"
        assert _record(h, run_id)["recovered"] == 0

    def test_purpose_and_model_are_recorded(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _analyse(h)
        with h.sessions() as session:
            call = session.scalar(
                select(LlmCall).where(LlmCall.run_id == run_id, LlmCall.purpose == "relocate")
            )
            assert call is not None
            assert call.model == "claude-haiku-5-5"
        request = next(
            r for r in h.anthropic.requests if "snippet" in str(r.get("output_config", ""))
        )
        text = request["messages"][0]["content"]
        assert "<diff path=api.py>" in text
        assert "this code does not exist anywhere" in text

    def test_gateway_failure_is_tolerated(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(relocate_reply=Reply.error(500, "api_error")))
        run_id = _analyse(h)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.status.value == "done"
        assert _findings(h, run_id)["Invented problem"].anchor_status is AnchorStatus.UNANCHORED


@pytest.fixture
def analysed(tmp_path: Path) -> tuple[Harness, int]:
    h = Harness(tmp_path)
    return h, _analyse(h)


def _recover(h: Harness, run_id: int, raws: list[RawFindingModel]) -> tuple[Any, Any]:
    with h.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        assert run.snapshot_id is not None
        view = load_snapshot_view(session, run.snapshot_id)
    read_lines = LineReader(local_mirror(h.services, view), view)
    lost = [Lost(raw) for raw in raws]
    outcome = recover_anchors(h.services, run_id, lost, view.files_by_path, read_lines)
    return outcome.recoveries, outcome.record


class TestLimits:
    def test_at_most_max_relocations_calls(self, analysed: tuple[Harness, int]) -> None:
        h, run_id = analysed
        before = len(h.anthropic.requests)
        raws = [_raw(f"missing {i}", path="api.py") for i in range(MAX_RELOCATIONS + 2)]
        recoveries, record = _recover(h, run_id, raws)
        assert len(h.anthropic.requests) - before == MAX_RELOCATIONS
        assert recoveries == [None] * (MAX_RELOCATIONS + 2)
        assert (record.asked, record.not_asked) == (
            MAX_RELOCATIONS,
            [
                f"2 not asked: only {MAX_RELOCATIONS} anchors are recovered by a model call "
                "per analysis"
            ],
        )

    def test_skipped_over_the_spending_cap(self, analysed: tuple[Harness, int]) -> None:
        h, run_id = analysed
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.config = {**run.config, "cost_cap": 0.0}
        before = len(h.anthropic.requests)
        recoveries, record = _recover(h, run_id, [_raw("missing", path="api.py")])
        assert len(h.anthropic.requests) == before
        assert recoveries == [None]
        assert record.asked == 0
        assert record.not_asked == ["1 not asked: the spending cap for this analysis was reached"]

    def test_files_outside_the_diff_are_not_asked(self, analysed: tuple[Harness, int]) -> None:
        h, run_id = analysed
        before = len(h.anthropic.requests)
        recoveries, record = _recover(h, run_id, [_raw("missing", path="unchanged.py")])
        assert len(h.anthropic.requests) == before
        assert (recoveries, record.asked) == ([None], 0)

    def test_cross_file_recovery_in_the_harness(self, analysed: tuple[Harness, int]) -> None:
        h, run_id = analysed
        (recovery,), record = _recover(h, run_id, [_raw(COUNT_QUOTE, path="config.py")])
        assert isinstance(recovery, Recovery)
        assert (recovery.anchor.path, recovery.anchor.start_line) == ("api.py", 11)
        assert (record.cross_file, record.asked) == (1, 0)


class TestCarried:
    def test_a_carried_finding_is_not_asked_again(self, tmp_path: Path) -> None:
        email = _finding("Email sent inline", "notify.py", "send_mail(customer)")
        h = Harness(
            tmp_path,
            Scenario(
                head_files={"notify.py": NOTIFY},
                agent_replies={"maintainability": _agent(email)},
                relocations={"Email": "send_email(order.customer, 'shipped')"},
            ),
        )
        first = _analyse(h)
        assert _findings(h, first)["Email sent inline"].start_line == 2
        assert _purposes(h, first).count("relocate") == 2

        # New commits touch api.py only: notify.py's finding is carried from the first run,
        # with the model's answer, so it is recovered again without a call.
        h.scenario.agent_replies["maintainability"] = _agent()
        h.push_new_commit()
        second = _analyse(h)
        email_again = _findings(h, second)["Email sent inline"]
        assert (email_again.path, email_again.start_line, email_again.anchor_status) == (
            "notify.py",
            2,
            AnchorStatus.RELOCATED,
        )
        assert email_again.evidence[0]["anchored_by"] == "model"
        # Only the invented finding in the changed api.py is asked about again.
        assert _purposes(h, second).count("relocate") == 1
        record = _record(h, second)
        assert record["not_asked"] == [
            "1 not asked again: an earlier analysis already asked; its answer was checked again"
        ]


class TestPathsTheMirrorRefuses:
    def test_a_path_with_dot_dot_is_unanchored_without_a_read(self) -> None:
        def refuse(_side: DiffSide, path: str) -> list[str] | None:
            raise AssertionError(f"read {path}")

        for path in ("core/a/../../b/Out.java", "/etc/passwd"):
            anchor = check_anchor(
                path=path,
                side=DiffSide.RIGHT,
                start_line=1,
                end_line=1,
                quote="x",
                diff_files={},
                read_lines=refuse,
            )
            assert anchor.status is AnchorStatus.UNANCHORED
