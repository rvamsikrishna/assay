"""Drafts and posted comments after new commits (Phase 4, step 2).

Drafts belong to a snapshot. When a run on a new snapshot finishes, the drafts still in play on
the snapshot it built on (draft, selected or already outdated) move to the new one:

- a draft whose lines are unchanged moves with them, its line numbers shifted through the diff
  between the two heads (or the two merge bases, for comments on the old side);
- a draft whose lines changed, whose file left the PR, or whose finding was fixed becomes
  outdated: kept, with the reason, but never posted;
- a draft from a finding that is still open points at that finding's row in the new run.

Posted comments get the same line check against the head they were posted on: once their lines
change, they are outdated, as GitHub shows them.

The git work happens first (`plan`); the database changes (`apply`) run in the transaction that
finishes the run, so no draft is left between the two snapshots.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from prwb.db.models import (
    AnalysisRun,
    DraftComment,
    DraftState,
    Finding,
    FindingState,
    PostedComment,
    PostedReview,
    PrSnapshot,
    Side,
)
from prwb.git.diff_parse import DiffFile, FileStatus, LineKind
from prwb.git.mirror import Mirror
from prwb.pipeline.incremental import IncrementalPlan

LINES_CHANGED = "the lines it was on changed in the new commits"
FILE_LEFT = "the PR no longer changes this file"
FINDING_FIXED = "the finding it came from was fixed"
_LIVE = (DraftState.DRAFT, DraftState.SELECTED, DraftState.OUTDATED)
# Posted drafts move too, so the record of what was sent stays with the review; their lines
# stay as posted. Discarded ones stay behind.
_MOVED = (*_LIVE, DraftState.POSTED)


def _map_line(diff_file: DiffFile, line: int) -> int | None:
    """Where an old line is in the new version, or None when it was changed or removed."""
    delta = 0
    for hunk in diff_file.hunks:
        last = hunk.old_start + hunk.old_lines - 1 if hunk.old_lines else hunk.old_start
        if hunk.old_lines and hunk.old_start <= line <= last:
            for diff_line in hunk.lines:
                if diff_line.old_no == line:
                    return diff_line.new_no if diff_line.kind is LineKind.CONTEXT else None
            return None  # pragma: no cover - every old line in a hunk's range is listed
        if last < line:
            delta += hunk.new_lines - hunk.old_lines
    return line + delta


def map_range(
    diff_file: DiffFile | None, path: str, start: int, end: int
) -> tuple[str, int, int] | None:
    """The same lines in the new version (path, start, end), or None if any of them changed.

    Lines inserted inside the range count as a change: the comment was about other code.
    """
    if diff_file is None:
        return path, start, end
    if diff_file.status is FileStatus.DELETED:
        return None
    mapped = [_map_line(diff_file, n) for n in range(start, end + 1)]
    if any(m is None for m in mapped):
        return None
    first, last = mapped[0], mapped[-1]
    if first is None or last is None or last - first != end - start:
        return None
    return diff_file.new_path or path, first, last


@dataclass
class Moves:
    """Everything `apply` needs from git, computed before the transaction."""

    old_snapshot_id: int | None = None
    new_snapshot_id: int | None = None
    # Diffs between the two versions, by old path, for each side.
    head_diff: dict[str, DiffFile] = field(default_factory=dict)
    base_diff: dict[str, DiffFile] = field(default_factory=dict)
    # Diffs from each posted review's head to the new head, by review id and old path.
    posted_diffs: dict[int, dict[str, DiffFile]] = field(default_factory=dict)
    paths_in_pr: set[str] = field(default_factory=set)


def _by_old_path(files: list[DiffFile]) -> dict[str, DiffFile]:
    return {str(f.old_path or f.new_path): f for f in files}


def plan(session: Session, mirror: Mirror, run: AnalysisRun) -> Moves:
    moves = Moves()
    changes = IncrementalPlan.from_json(run.config.get("changes"))
    new = session.get(PrSnapshot, run.snapshot_id) if run.snapshot_id else None
    if new is None:
        return moves
    moves.new_snapshot_id = new.id
    moves.paths_in_pr = {str(f.get("new_path") or f.get("old_path")) for f in new.files}
    baseline = session.get(AnalysisRun, changes.baseline_run_id) if changes else None
    old = (
        session.get(PrSnapshot, baseline.snapshot_id)
        if baseline is not None and baseline.snapshot_id is not None
        else None
    )
    if old is not None and old.id != new.id:
        moves.old_snapshot_id = old.id
        moves.head_diff = _by_old_path(mirror.diff(old.head_sha, new.head_sha))
        moves.base_diff = _by_old_path(mirror.diff(old.merge_base_sha, new.merge_base_sha))
    for review in session.scalars(
        select(PostedReview).where(
            PostedReview.pr_id == run.pr_id, PostedReview.head_sha != new.head_sha
        )
    ):
        if any(not c.outdated for c in review.comments) and mirror.has_commit(review.head_sha):
            moves.posted_diffs[review.id] = _by_old_path(mirror.diff(review.head_sha, new.head_sha))
    return moves


def apply(session: Session, moves: Moves, run_id: int) -> dict[str, int]:
    """Move the drafts and mark posted comments. Returns counts for the run's record."""
    counts = {"moved": 0, "outdated": 0, "posted_outdated": 0}
    if moves.old_snapshot_id is not None and moves.new_snapshot_id is not None:
        successors = {
            f.previous_finding_id: f
            for f in session.scalars(
                select(Finding).where(
                    Finding.run_id == run_id, Finding.previous_finding_id.is_not(None)
                )
            )
        }
        for draft in session.scalars(
            select(DraftComment).where(
                DraftComment.snapshot_id == moves.old_snapshot_id, DraftComment.state.in_(_MOVED)
            )
        ):
            draft.snapshot_id = moves.new_snapshot_id
            if draft.state is DraftState.POSTED:
                continue
            reason = _move(draft, moves, successors)
            if reason is not None:
                if draft.state is not DraftState.OUTDATED:
                    counts["outdated"] += 1
                draft.state = DraftState.OUTDATED
                draft.outdated_reason = reason
            else:
                counts["moved"] += 1
    for review_id, diffs in moves.posted_diffs.items():
        for comment in session.scalars(
            select(PostedComment).where(
                PostedComment.posted_review_id == review_id, PostedComment.outdated.is_(False)
            )
        ):
            if comment.side is Side.LEFT:
                continue  # the old side moves only when the base does; GitHub keeps it
            start = comment.start_line or comment.line
            if map_range(diffs.get(comment.path), comment.path, start, comment.line) is None:
                comment.outdated = True
                counts["posted_outdated"] += 1
    return counts


def _move(draft: DraftComment, moves: Moves, successors: dict[int | None, Finding]) -> str | None:
    """Re-anchor one draft on the new snapshot. Returns why it is outdated, or None."""
    if draft.state is DraftState.OUTDATED:
        return draft.outdated_reason or LINES_CHANGED
    successor = successors.get(draft.source_finding_id)
    if successor is not None:
        draft.source_finding_id = successor.id
        if successor.state is FindingState.FIXED:
            return FINDING_FIXED
    if draft.path is None or draft.start_line is None or draft.end_line is None:
        return None  # goes in the review body; nothing to anchor
    diffs = moves.base_diff if draft.side is Side.LEFT else moves.head_diff
    mapped = map_range(diffs.get(draft.path), draft.path, draft.start_line, draft.end_line)
    if mapped is None:
        return LINES_CHANGED
    path, start, end = mapped
    if path not in moves.paths_in_pr:
        return FILE_LEFT
    draft.path, draft.start_line, draft.end_line = path, start, end
    return None
