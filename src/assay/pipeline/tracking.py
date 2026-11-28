"""Findings across commits: still open, new, or fixed (Phase 4, step 2).

After merging, each finding is compared with the findings of the run this one builds on (the
latest finished run, recorded at ingest as the run's "changes"). Findings are the same when any
of their fingerprints match; merging keeps every fingerprint it folds in.

- A match is still open. In a file whose change did not move, the earlier verification still
  holds and is kept, so the finding is not verified again.
- A finding with no match is new.
- An earlier open finding with no match in a file that changed is re-checked by the small
  model against the changes since and the file as it is now. Fixed ones are kept in this run
  in the fixed state, so the reviewer can see what was resolved; still-present and unclear
  ones are carried forward as open, anchored again at the new head.
- An earlier finding in a file the PR no longer changes is fixed without a call.
- A finding you raised with your points (assay.follow_up.points) that no agent raises again is
  carried forward open when its file did not change, without a call: no agent would raise it.

The first analysis of a PR has nothing to compare with and leaves `change` empty.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    AnchorStatus,
    ConfidenceTier,
    Finding,
    FindingState,
    PrSnapshot,
    Side,
)
from assay.follow_up.sources import is_yours
from assay.git.diff_parse import DiffSide
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.budget import OVER_CAP, over_cap
from assay.pipeline.common import (
    LineReader,
    PipelineError,
    SnapshotView,
    load_snapshot_view,
    local_mirror,
)
from assay.pipeline.incremental import IncrementalPlan
from assay.pipeline.specialists import run_in_parallel
from assay.review.anchor import check_anchor
from assay.review.prompts import RECHECK
from assay.review.schema import RECHECK_SCHEMA, RecheckOutput
from assay.services import Services

MAX_RECHECKS: Final = 15
_DIFF_CHARS: Final = 20_000
_WHOLE_FILE_LINES: Final = 400
_WINDOW: Final = 60
# Verification outcomes worth keeping when the code they judged did not change.
_KEPT_VERIFICATIONS: Final = ("confirmed", "plausible", "refuted")
_LIVE_STATES: Final = (FindingState.OPEN, FindingState.CONVERTED)


@dataclass(frozen=True)
class Recheck:
    # fixed, still_present or unclear; kept for your own finding, carried without a call.
    status: str
    reason: str


@dataclass(frozen=True)
class _Earlier:
    """An earlier finding, detached from its session."""

    id: int
    state: FindingState
    path: str | None
    fingerprints: list[str]
    data: dict[str, Any]


def _fingerprints(finding: Finding) -> list[str]:
    # Unset (None) until the row is flushed.
    return list(dict.fromkeys([finding.fingerprint, *(finding.fingerprints or [])]))


_COPIED = (
    "shortlisted",
    "category",
    "severity",
    "confidence_tier",
    "confidence_basis",
    "title",
    "why_it_matters",
    "detail",
    "path",
    "side",
    "start_line",
    "end_line",
    "in_diff",
    "anchor_status",
    "evidence",
    "assumptions",
    "suggested_fix",
    "sources",
    "verification",
    "related",
    "fingerprint",
    "fingerprints",
)


def _detach(finding: Finding) -> _Earlier:
    return _Earlier(
        id=finding.id,
        state=finding.state,
        path=finding.path,
        fingerprints=_fingerprints(finding),
        data={name: getattr(finding, name) for name in _COPIED},
    )


def stage_track(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is None or run.snapshot_id is None:
            raise PipelineError(f"analysis run {run_id} has no snapshot")
        changes = IncrementalPlan.from_json(run.config.get("changes"))
        if changes is None:
            return
        view = load_snapshot_view(session, run.snapshot_id)
        baseline = session.get(AnalysisRun, changes.baseline_run_id)
        old_snapshot = (
            session.get(PrSnapshot, baseline.snapshot_id)
            if baseline is not None and baseline.snapshot_id is not None
            else None
        )
        if old_snapshot is None:
            return
        old_head = old_snapshot.head_sha
        earlier = [
            _detach(f)
            for f in session.scalars(
                select(Finding).where(Finding.run_id == changes.baseline_run_id)
            )
        ]
        _undo_earlier_attempt(session, run)
        matched = _match_current(session, run_id, earlier, changes)

    unmatched = [e for e in earlier if e.id not in matched and e.state in _LIVE_STATES]
    gone = [e for e in unmatched if e.path in changes.review_only]
    kept = [
        e for e in unmatched if e.path not in changes.review_only and is_yours(e.data["sources"])
    ]
    outcomes, asked = recheck_all(services, run_id, view, old_head, gone)
    for item in kept:
        outcomes[item.id] = Recheck("kept", "you raised it, and its file did not change")
    _store(services, run_id, view, gone + kept, outcomes, asked)


def _undo_earlier_attempt(session: Session, run: AnalysisRun) -> None:
    """A resumed run starts this stage again: drop what an interrupted attempt carried."""
    carried = (run.config.get("tracking") or {}).get("carried_ids", [])
    for finding in session.scalars(select(Finding).where(Finding.id.in_(carried))):
        session.delete(finding)
    for finding in session.scalars(select(Finding).where(Finding.run_id == run.id)):
        finding.change = None
        finding.change_reason = None
        finding.previous_finding_id = None
    session.flush()


def _match_current(
    session: Session,
    run_id: int,
    earlier: list[_Earlier],
    changes: IncrementalPlan,
) -> set[int]:
    """Mark this run's findings still open or new. Returns the earlier ids they matched."""
    by_fingerprint: dict[str, _Earlier] = {}
    for item in earlier:
        for fp in item.fingerprints:
            by_fingerprint.setdefault(fp, item)
    matched: set[int] = set()
    for finding in session.scalars(select(Finding).where(Finding.run_id == run_id)):
        before = next(
            (by_fingerprint[fp] for fp in _fingerprints(finding) if fp in by_fingerprint), None
        )
        if before is None:
            finding.change = "new"
            continue
        matched.add(before.id)
        if before.state is FindingState.FIXED:
            finding.change = "new"
            finding.change_reason = "marked fixed at the last analysis, and raised again"
            continue
        finding.change = "still_open"
        finding.previous_finding_id = before.id
        if before.state is FindingState.CONVERTED and finding.state is FindingState.OPEN:
            finding.state = FindingState.CONVERTED
        # Your pick for the review holds for the same problem at the new head.
        if before.data["shortlisted"]:
            finding.shortlisted = True
        if finding.path not in changes.review_only:
            _keep_verification(finding, before)
    return matched


def _keep_verification(finding: Finding, before: _Earlier) -> None:
    """The code did not change, so the earlier verifier's judgement still holds."""
    verification = dict(before.data["verification"] or {})
    if verification.get("status") not in _KEPT_VERIFICATIONS:
        return
    if finding.verification.get("status") == "deterministic":
        return
    finding.verification = {**verification, "kept_from_finding": before.id}
    finding.severity = before.data["severity"]
    finding.confidence_tier = before.data["confidence_tier"]
    finding.confidence_basis = f"{before.data['confidence_basis']} (verified at the last analysis)"
    if verification.get("status") == "refuted" and finding.state is FindingState.OPEN:
        finding.state = FindingState.REJECTED


# --- re-checking findings in changed files --------------------------------------------------


def _numbered(lines: list[str], start: int, end: int) -> str:
    return "\n".join(f"{n:>6} | {lines[n - 1]}" for n in range(start, end + 1))


def recheck_payload(item: _Earlier, changes_diff: str, current: list[str] | None) -> str:
    data = item.data
    quote = data["evidence"][0].get("quote", "") if data["evidence"] else ""
    finding = {
        "title": data["title"],
        "category": data["category"],
        "severity": data["severity"].value,
        "why_it_matters": data["why_it_matters"],
        "detail": str(data["detail"])[:4000],
        "location_when_raised": {
            "path": item.path,
            "start_line": data["start_line"],
            "end_line": data["end_line"],
        },
        "quoted_code_when_raised": quote,
    }
    parts = ["Finding (JSON):", json.dumps(finding, indent=1)]
    parts += ["", "<changes_since>", changes_diff[:_DIFF_CHARS] or "(none)", "</changes_since>"]
    if current is None:
        parts += ["", "<file_now>", "(the file does not exist at the new head)", "</file_now>"]
    else:
        total = len(current)
        if total <= _WHOLE_FILE_LINES:
            start, end = 1, total
        else:
            middle = int(data["start_line"] or 1)
            start, end = max(1, middle - _WINDOW), min(total, middle + _WINDOW)
        parts += ["", f"<file_now lines={start}-{end} of {total}>"]
        parts += [_numbered(current, start, end) if total else "(empty)", "</file_now>"]
    return "\n".join(parts)


def ask_recheck(services: Services, run_id: int, user: str) -> Recheck:
    request = LlmRequest(
        purpose="recheck",
        model=services.model("small"),
        system=[SystemBlock(RECHECK)],
        user=user,
        schema=RECHECK_SCHEMA,
        max_tokens=2000,
        effort="low",
        run_id=run_id,
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        return Recheck("unclear", f"the re-check failed ({exc})")
    if result.refused or result.data is None:
        return Recheck("unclear", "the re-check model declined")
    try:
        output = RecheckOutput.model_validate(result.data)
    except ValidationError:
        return Recheck("unclear", "the re-check answer did not match the schema")
    return Recheck(output.status, output.reason.strip())


def recheck_all(
    services: Services,
    run_id: int,
    view: SnapshotView,
    old_head: str,
    gone: list[_Earlier],
) -> tuple[dict[int, Recheck], int]:
    """A decision for each earlier finding that did not come back, by its id, and how many
    were asked of the model."""
    outcomes: dict[int, Recheck] = {}
    to_ask: list[_Earlier] = []
    for item in gone:
        if item.path not in view.files_by_path:
            outcomes[item.id] = Recheck("fixed", f"the PR no longer changes {item.path}")
        elif len(to_ask) >= MAX_RECHECKS:
            outcomes[item.id] = Recheck(
                "unclear", f"not re-checked: only {MAX_RECHECKS} are re-checked per analysis"
            )
        else:
            to_ask.append(item)
    if not to_ask:
        return outcomes, 0
    mirror = local_mirror(services, view)
    read_lines = LineReader(mirror, view)

    def task(item: _Earlier, on_start: Callable[[], None]) -> None:
        on_start()
        if over_cap(services, run_id):
            outcomes[item.id] = Recheck("unclear", f"not re-checked: {OVER_CAP}")
            return
        path = str(item.path)
        changes_diff = mirror.diff_text(old_head, view.head_sha, [path])
        user = recheck_payload(item, changes_diff, read_lines(DiffSide.RIGHT, path))
        outcomes[item.id] = ask_recheck(services, run_id, user)

    run_in_parallel([partial(task, item) for item in to_ask])
    return outcomes, len(to_ask)


def _carry(item: _Earlier, outcome: Recheck, view: SnapshotView, read_lines: LineReader) -> Finding:
    """The earlier finding as a finding of this run: fixed, or still open at the new head."""
    finding = Finding(**item.data)
    finding.fingerprints = list(item.fingerprints)
    finding.previous_finding_id = item.id
    finding.head_sha = view.head_sha
    finding.pr_id = view.pr_id
    if outcome.status == "fixed":
        finding.state = FindingState.FIXED
        finding.change = "fixed"
        finding.change_reason = outcome.reason or "fixed by the new commits"
        return finding
    finding.state = item.state
    finding.change = "still_open"
    if outcome.status == "kept":
        finding.change_reason = outcome.reason
    elif outcome.status == "still_present":
        finding.change_reason = f"re-checked after new commits: {outcome.reason}"
    else:
        finding.change_reason = f"may be fixed; could not tell: {outcome.reason}"
    quote = item.data["evidence"][0].get("quote", "") if item.data["evidence"] else ""
    side = DiffSide(item.data["side"].value) if item.data["side"] else DiffSide.RIGHT
    anchor = check_anchor(
        path=str(item.path),
        side=side,
        start_line=int(item.data["start_line"] or 1),
        end_line=int(item.data["end_line"] or item.data["start_line"] or 1),
        quote=quote,
        diff_files=view.files_by_path,
        read_lines=read_lines,
    )
    finding.anchor_status = anchor.status
    finding.start_line = anchor.start_line
    finding.end_line = anchor.end_line
    finding.in_diff = anchor.in_diff
    finding.side = Side(anchor.side.value)
    if anchor.status is AnchorStatus.UNANCHORED:
        finding.confidence_tier = ConfidenceTier.SPECULATIVE
        finding.suggested_fix = None
    elif finding.suggested_fix is not None:
        finding.suggested_fix = {
            **finding.suggested_fix,
            "start_line": anchor.start_line,
            "end_line": anchor.end_line,
        }
    return finding


def _store(
    services: Services,
    run_id: int,
    view: SnapshotView,
    gone: list[_Earlier],
    outcomes: dict[int, Recheck],
    asked: int,
) -> None:
    read_lines = LineReader(local_mirror(services, view), view)
    carried = [_carry(item, outcomes[item.id], view, read_lines) for item in gone]
    with session_scope(services.sessions) as session:
        for finding in carried:
            finding.run_id = run_id
            session.add(finding)
        session.flush()
        counts = {"new": 0, "still_open": 0, "fixed": 0}
        for change in session.scalars(select(Finding.change).where(Finding.run_id == run_id)):
            if change in counts:
                counts[change] += 1
        run = session.get(AnalysisRun, run_id)
        if run is not None:
            run.config = {
                **run.config,
                "tracking": {
                    **counts,
                    "rechecked": asked,
                    "carried_ids": [f.id for f in carried],
                },
            }
