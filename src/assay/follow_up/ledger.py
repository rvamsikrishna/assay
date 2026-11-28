"""Where each comment you posted stands, and how many remain (Follow-up, step 1).

A comment made from a finding follows that finding through the analyses since: tracking
(pipeline.tracking) links each run's finding to the one it continues (`previous_finding_id`),
and marks it fixed when the new commits removed the problem. A comment you wrote yourself has
no finding, so only the lines it was on tell anything.

Statuses, worked out on every read and never stored:
- fixed: the finding was marked fixed;
- open: an analysis at a newer head still finds it, or its lines did not change;
- changed: its lines changed, but no analysis has looked since (or it has no finding);
- waiting: nothing has changed yet;
- settled: you accepted the author's reply, or dropped the comment.

Fixed and settled ones are done; the rest are remaining.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.db.models import (
    DraftComment,
    Finding,
    FindingState,
    PostedComment,
    PostedReview,
    PrSnapshot,
)
from assay.pipeline.common import latest_run

FIXED: Final = "fixed"
OPEN: Final = "open"
CHANGED: Final = "changed"
WAITING: Final = "waiting"
SETTLED: Final = "settled"
DONE: Final = (FIXED, SETTLED)


@dataclass
class CommentState:
    comment: PostedComment
    review: PostedReview
    status: str
    reason: str
    # The comment's finding as the latest analysis has it, when it came from one.
    finding: Finding | None


@dataclass(frozen=True)
class _Context:
    analysed_head: str | None
    # Finding rows by id, and each finding's successor in a later run.
    findings: dict[int, Finding]
    successors: dict[int, Finding]
    drafts: dict[int, DraftComment]


def _load(session: Session, pr_id: int) -> _Context:
    done = latest_run(session, pr_id, done_only=True)
    snapshot = session.get(PrSnapshot, done.snapshot_id) if done and done.snapshot_id else None
    findings = {f.id: f for f in session.scalars(select(Finding).where(Finding.pr_id == pr_id))}
    successors = {
        f.previous_finding_id: f for f in findings.values() if f.previous_finding_id is not None
    }
    drafts = {
        d.id: d for d in session.scalars(select(DraftComment).where(DraftComment.pr_id == pr_id))
    }
    return _Context(snapshot.head_sha if snapshot else None, findings, successors, drafts)


def _latest(finding: Finding, successors: dict[int, Finding]) -> Finding:
    """The finding as the newest analysis that carried it has it."""
    seen = {finding.id}
    while (after := successors.get(finding.id)) is not None and after.id not in seen:
        seen.add(after.id)
        finding = after
    return finding


def comment_states(session: Session, pr_id: int) -> list[CommentState]:
    """Every comment you posted on the PR, oldest review first."""
    reviews = list(
        session.scalars(
            select(PostedReview).where(PostedReview.pr_id == pr_id).order_by(PostedReview.id)
        )
    )
    if not any(r.comments for r in reviews):
        return []
    ctx = _load(session, pr_id)
    states: list[CommentState] = []
    for review in reviews:
        for comment in review.comments:
            states.append(_state(comment, review, ctx))
    return states


def _state(comment: PostedComment, review: PostedReview, ctx: _Context) -> CommentState:
    if comment.settled:
        reason = (
            "you accepted the author's reply"
            if comment.settled == "reply_accepted"
            else "you dropped it"
        )
        return CommentState(comment, review, SETTLED, reason, _finding_of(comment, ctx))
    finding = _finding_of(comment, ctx)
    analysed_since = ctx.analysed_head is not None and ctx.analysed_head != review.head_sha
    if finding is not None and finding.state is FindingState.FIXED:
        return CommentState(
            comment, review, FIXED, finding.change_reason or "fixed by the new commits", finding
        )
    if finding is not None and analysed_since and finding.head_sha == ctx.analysed_head:
        reason = finding.change_reason or "the analysis at the new head still finds it"
        return CommentState(comment, review, OPEN, reason, finding)
    if comment.anchored_lines_changed:
        reason = (
            "its lines changed; the next analysis will check it"
            if finding is not None and not analysed_since
            else "its lines changed; check whether that answers it"
        )
        return CommentState(comment, review, CHANGED, reason, finding)
    if analysed_since or comment.anchored_lines_changed is False:
        return CommentState(comment, review, OPEN, "its lines have not changed", finding)
    return CommentState(comment, review, WAITING, "no new commits yet", finding)


def _finding_of(comment: PostedComment, ctx: _Context) -> Finding | None:
    draft = ctx.drafts.get(comment.draft_id) if comment.draft_id is not None else None
    source = (
        ctx.findings.get(draft.source_finding_id) if draft and draft.source_finding_id else None
    )
    return _latest(source, ctx.successors) if source is not None else None


# --- counts ---------------------------------------------------------------------------------


def counts(states: list[CommentState]) -> dict[str, int]:
    tally = dict.fromkeys((FIXED, OPEN, CHANGED, WAITING, SETTLED), 0)
    for state in states:
        tally[state.status] += 1
    return {
        "posted": len(states),
        "remaining": sum(1 for s in states if s.status not in DONE),
        **tally,
    }
