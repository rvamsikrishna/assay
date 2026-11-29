"""How each agent is doing: how often its findings are acted on, and what it misses.

Accept and dismiss rates show how often an agent is right. They say nothing about what it
misses, so every comment the reviewer writes by hand under a heading, on lines no finding
covers, counts as a miss for that heading (PLAN.md section 4, "Keeping false positives down").

Counted over each PR's latest finished assessment, so re-analysing a PR does not count its
findings twice.

What happened after posting is the signal that matters most (PLAN.md Phase 6), so each posted
comment from a finding gets one outcome for the agents that raised it:
- addressed: the lines it was on changed after it was posted, or its thread was resolved;
- pushed back: you accepted the author's reply, or the follow-up judged the reply right;
- otherwise still waiting.
Both signals are noisy, which PLAN.md says; together they are the best this machine sees.
Cost per addressed comment (the agent's spend on its latest runs, over the comments of its that
were addressed) is the number to judge other changes against. Dismissals count by the reason you
gave, since "wrong" and "not worth raising" call for different fixes.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.db.models import (
    AnalysisRun,
    DraftComment,
    DraftOrigin,
    DraftState,
    Finding,
    FindingState,
    PostedComment,
    PullRequest,
    RunStatus,
)


@dataclass
class AgentStats:
    raised: int = 0
    drafted: int = 0
    posted: int = 0
    dismissed: int = 0
    rejected: int = 0
    # Posted comments from its findings, by what happened after (see the module docstring).
    addressed: int = 0
    pushed_back: int = 0
    outcomes_known: int = 0
    dismissed_because: Counter[str] = field(default_factory=Counter)
    cost_usd: float = 0.0

    @property
    def address_rate(self) -> float | None:
        """Share of its posted comments that were addressed."""
        return round(self.addressed / self.outcomes_known, 3) if self.outcomes_known else None

    @property
    def cost_per_addressed(self) -> float | None:
        return round(self.cost_usd / self.addressed, 4) if self.addressed else None

    @property
    def accept_rate(self) -> float | None:
        """Share of decided findings the reviewer kept (drafted), against those dismissed."""
        decided = self.drafted + self.dismissed
        return round(self.drafted / decided, 3) if decided else None

    def to_json(self) -> dict[str, Any]:
        return {
            "raised": self.raised,
            "drafted": self.drafted,
            "posted": self.posted,
            "dismissed": self.dismissed,
            "rejected": self.rejected,
            "accept_rate": self.accept_rate,
            "addressed": self.addressed,
            "pushed_back": self.pushed_back,
            "address_rate": self.address_rate,
            "dismissed_because": dict(sorted(self.dismissed_because.items())),
            "cost_usd": round(self.cost_usd, 4),
            "cost_per_addressed": self.cost_per_addressed,
        }


@dataclass
class Report:
    agents: dict[str, AgentStats] = field(default_factory=dict)
    misses: Counter[str] = field(default_factory=Counter)


def _latest_done_runs(session: Session) -> list[AnalysisRun]:
    runs: list[AnalysisRun] = []
    for pr_id in session.scalars(select(PullRequest.id)):
        run = session.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.pr_id == pr_id, AnalysisRun.status == RunStatus.DONE)
            .order_by(AnalysisRun.id.desc())
            .limit(1)
        )
        if run is not None:
            runs.append(run)
    return runs


def _overlaps(draft: DraftComment, finding: Finding) -> bool:
    if draft.path != finding.path or draft.side != finding.side:
        return False
    if None in (draft.start_line, draft.end_line, finding.start_line, finding.end_line):
        return False
    return bool(
        (draft.start_line or 0) <= (finding.end_line or 0)
        and (finding.start_line or 0) <= (draft.end_line or 0)
    )


def comment_outcome(comment: PostedComment) -> str:
    """What happened to a posted comment: "addressed", "pushed_back", or "waiting"."""
    if comment.anchored_lines_changed or comment.thread_resolved:
        return "addressed"
    if comment.settled == "reply_accepted" or (comment.reply_check or {}).get("verdict") == (
        "reply_holds"
    ):
        return "pushed_back"
    return "waiting"


def _add_outcomes(session: Session, report: Report) -> None:
    rows = session.execute(
        select(PostedComment, Finding)
        .join(DraftComment, PostedComment.draft_id == DraftComment.id)
        .join(Finding, DraftComment.source_finding_id == Finding.id)
    )
    for comment, finding in rows:
        outcome = comment_outcome(comment)
        for agent in {str(s.get("agent")) for s in finding.sources}:
            stats = report.agents.setdefault(agent, AgentStats())
            stats.outcomes_known += 1
            stats.addressed += outcome == "addressed"
            stats.pushed_back += outcome == "pushed_back"


def build_report(session: Session) -> Report:
    report = Report()
    _add_outcomes(session, report)
    for run in _latest_done_runs(session):
        for agent_run in run.agent_runs:
            stats = report.agents.setdefault(agent_run.agent_slug, AgentStats())
            stats.cost_usd += float(agent_run.cost_usd or 0.0)
        findings = list(run.findings)
        drafts = list(session.scalars(select(DraftComment).where(DraftComment.pr_id == run.pr_id)))
        posted = {
            d.source_finding_id
            for d in drafts
            if d.state is DraftState.POSTED and d.source_finding_id is not None
        }
        for finding in findings:
            if finding.state in (FindingState.FIXED, FindingState.SUPPRESSED):
                # A copy kept to show it was resolved, or hidden by the reviewer's own rule.
                continue
            for agent in {str(s.get("agent")) for s in finding.sources}:
                stats = report.agents.setdefault(agent, AgentStats())
                stats.raised += 1
                if finding.state is FindingState.CONVERTED:
                    stats.drafted += 1
                    stats.posted += finding.id in posted
                elif finding.state is FindingState.DISMISSED:
                    stats.dismissed += 1
                    if finding.dismiss_reason:
                        stats.dismissed_because[finding.dismiss_reason] += 1
                elif finding.state is FindingState.REJECTED:
                    stats.rejected += 1
        for draft in drafts:
            if (
                draft.origin is DraftOrigin.MANUAL
                and draft.state is not DraftState.DISCARDED
                and draft.category
                and draft.snapshot_id == run.snapshot_id
                and not any(_overlaps(draft, f) for f in findings)
            ):
                report.misses[draft.category] += 1
    return report
