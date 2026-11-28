"""Screening findings before they are verified (after Kodus's safeguard and Anthropic's
code-review plugin).

One small-model call answers four yes-or-no questions about each open, anchored finding,
shown with the code it points at, each line marked as changed by the PR or not: is the problem
already there before the PR, is it only an opinion, does it need an input nothing shows will
occur, and does it name a concrete defect. The model does not judge whether a finding is right;
code decides what follows:

- a finding about a problem already there before the PR, none of whose lines the PR changes, is
  set aside: rejected, kept and shown apart like a refuted one. Never a critical one.
- an opinion that names no concrete defect is capped at low severity and not verified;
- a concrete defect of high or critical severity that needs no unshown input gets the
  tool-using check; every other finding of medium or above is checked together, against the
  pack, which costs a fraction of a tool-using check.

A screening that fails leaves every finding as it was, verified as before. Each finding's
answers are kept in its verification record ("screen"), so a resumed run does not ask again.
"""

from __future__ import annotations

from typing import Any, Final

from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import AnchorStatus, Finding, FindingState, Severity
from assay.git.diff_parse import DiffFile, DiffSide, LineKind
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.budget import over_cap
from assay.pipeline.common import LineReader, SnapshotView, local_mirror
from assay.review.prompts import SCREENER
from assay.review.schema import SCREENING_SCHEMA
from assay.services import Services

PURPOSE: Final = "screen"
SCREEN_KEY: Final = "screen"
# How many findings one call screens, and how many a run screens at most.
BATCH_SIZE: Final = 20
MAX_SCREENED: Final = 80
# The code shown with a finding: its lines and a little around them, at most this many.
_AROUND: Final = 2
_MAX_LINES: Final = 16
_DETAIL_CHARS: Final = 800
# Decided by an earlier step: not screened.
_DECIDED: Final = ("deterministic", "confirmed", "plausible", "refuted", "failed")

SET_ASIDE: Final = "set_aside"
OPINION: Final = "opinion"
TOOLS: Final = "tools"
TOGETHER: Final = "together"
NO_CHECK: Final = "none"
SET_ASIDE_BASIS: Final = (
    "set aside: the problem was there before this PR and it changes none of its lines"
)
OPINION_REASON: Final = "an opinion, not a defect"


def route(finding: Finding) -> str | None:
    """Where screening sent the finding, or None when it was not screened."""
    screen = finding.verification.get(SCREEN_KEY)
    return str(screen["route"]) if isinstance(screen, dict) and "route" in screen else None


def to_screen(findings: list[Finding]) -> list[Finding]:
    return [
        f
        for f in findings
        if f.state is FindingState.OPEN
        and f.anchor_status is not AnchorStatus.UNANCHORED
        and f.path is not None
        and f.start_line is not None
        and f.verification.get("status") not in _DECIDED
        and route(f) is None
    ][:MAX_SCREENED]


def changed_lines(diff_file: DiffFile | None, side: DiffSide) -> set[int]:
    """The lines the PR adds (head) or removes (base) in a file."""
    if diff_file is None:
        return set()
    if side is DiffSide.RIGHT:
        return {
            line.new_no
            for hunk in diff_file.hunks
            for line in hunk.lines
            if line.kind is LineKind.ADD and line.new_no is not None
        }
    return {
        line.old_no
        for hunk in diff_file.hunks
        for line in hunk.lines
        if line.kind is LineKind.DELETE and line.old_no is not None
    }


def _side(finding: Finding) -> DiffSide:
    return (
        DiffSide.LEFT
        if finding.side is not None and finding.side.value == "LEFT"
        else DiffSide.RIGHT
    )


def _span(finding: Finding) -> range:
    start = finding.start_line or 1
    return range(start, (finding.end_line or start) + 1)


def touches_change(finding: Finding, view: SnapshotView) -> bool:
    """Whether any line the finding is about is one the PR changes."""
    changed = changed_lines(view.files_by_path.get(finding.path or ""), _side(finding))
    return any(n in changed for n in _span(finding))


def _code(finding: Finding, view: SnapshotView, read_lines: LineReader) -> str:
    side = _side(finding)
    lines = read_lines(side, finding.path or "")
    if not lines:
        return "(the code could not be read)"
    changed = changed_lines(view.files_by_path.get(finding.path or ""), side)
    span = _span(finding)
    first = max(1, span.start - _AROUND)
    last = min(len(lines), span.stop - 1 + _AROUND, first + _MAX_LINES - 1)
    version = "base, before the PR" if side is DiffSide.LEFT else "head, with the PR"
    out = [f"Code ({version}); * marks a line this PR changes:"]
    out += [
        f"{'*' if n in changed else ' '} {n:>5} | {lines[n - 1]}" for n in range(first, last + 1)
    ]
    return "\n".join(out)


def finding_text(number: int, finding: Finding, view: SnapshotView, read_lines: LineReader) -> str:
    lines = (
        f"Finding {number}: [{finding.severity.value}, {finding.category}] {finding.title}",
        f"At {finding.path}:{_span(finding).start}-{_span(finding).stop - 1}",
        f"Why it matters: {finding.why_it_matters}",
        f"Detail: {finding.detail[:_DETAIL_CHARS]}",
        _code(finding, view, read_lines),
    )
    return "\n".join(lines)


def decide(finding: Finding, answers: dict[str, Any], view: SnapshotView) -> str:
    """The route for a screened finding. A set-aside needs the code to agree: none of the
    finding's lines is one the PR changes."""
    pre_existing = bool(answers.get("pre_existing"))
    concrete = bool(answers.get("concrete_defect"))
    if (
        pre_existing
        and finding.severity is not Severity.CRITICAL
        and not touches_change(finding, view)
    ):
        return SET_ASIDE
    if answers.get("opinion_only") and not concrete:
        return OPINION
    if finding.severity.rank < Severity.MEDIUM.rank:
        return NO_CHECK
    if (
        finding.severity.rank >= Severity.HIGH.rank
        and concrete
        and not answers.get("needs_unshown_input")
    ):
        return TOOLS
    return TOGETHER


def apply_route(finding: Finding, answers: dict[str, Any], decided: str) -> None:
    screen = {
        "route": decided,
        "reason": str(answers.get("reason", "")),
        **{
            key: bool(answers.get(key))
            for key in ("pre_existing", "opinion_only", "needs_unshown_input", "concrete_defect")
        },
    }
    if decided == SET_ASIDE:
        finding.state = FindingState.REJECTED
        finding.verification = {
            "status": "refuted",
            "method": PURPOSE,
            "notes": screen["reason"],
            "evidence": [],
            SCREEN_KEY: screen,
        }
        finding.confidence_basis = SET_ASIDE_BASIS
        return
    if decided == OPINION:
        verification: dict[str, Any] = {
            **finding.verification,
            "status": "not_run",
            "reason": OPINION_REASON,
            SCREEN_KEY: screen,
        }
        if finding.severity.rank > Severity.LOW.rank:
            verification["original_severity"] = finding.severity.value
            finding.severity = Severity.LOW
        finding.verification = verification
        if "not verified" not in finding.confidence_basis:
            finding.confidence_basis += f"; not verified: {OPINION_REASON}"
        return
    finding.verification = {**finding.verification, SCREEN_KEY: screen}


def screen_findings(services: Services, run_id: int, view: SnapshotView) -> int:
    """Screen the run's open findings and record each one's route. Returns how many were
    screened; a failed call leaves its findings unscreened."""
    with services.sessions() as session:
        findings = list(session.scalars(select(Finding).where(Finding.run_id == run_id)))
        waiting = [f.id for f in to_screen(findings)]
    read_lines = LineReader(local_mirror(services, view), view)
    screened = 0
    for start in range(0, len(waiting), BATCH_SIZE):
        if over_cap(services, run_id):
            break
        screened += _screen_batch(
            services, run_id, view, read_lines, waiting[start : start + BATCH_SIZE]
        )
    return screened


def _screen_batch(
    services: Services,
    run_id: int,
    view: SnapshotView,
    read_lines: LineReader,
    finding_ids: list[int],
) -> int:
    with services.sessions() as session:
        findings = [f for f in (session.get(Finding, i) for i in finding_ids) if f is not None]
        text = "\n\n".join(
            finding_text(n, f, view, read_lines) for n, f in enumerate(findings, start=1)
        )
    request = LlmRequest(
        purpose=PURPOSE,
        model=services.model("small"),
        system=[SystemBlock(SCREENER)],
        user=text,
        schema=SCREENING_SCHEMA,
        max_tokens=8000,
        run_id=run_id,
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError:
        return 0
    if result.refused or not result.data:
        return 0
    answers: dict[int, dict[str, Any]] = {}
    for item in result.data.get("screens", []):
        number = item.get("finding") if isinstance(item, dict) else None
        if isinstance(number, int) and 1 <= number <= len(finding_ids) and number not in answers:
            answers[number] = item
    with session_scope(services.sessions) as session:
        for number, finding_id in enumerate(finding_ids, start=1):
            finding = session.get(Finding, finding_id)
            if finding is None or number not in answers:
                continue
            apply_route(finding, answers[number], decide(finding, answers[number], view))
    return len(answers)
