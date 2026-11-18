"""Read models for the API: plain dicts built from the database."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from prwb.analysis.risk import risk_parts
from prwb.db.models import (
    AgentRun,
    AnalysisRun,
    DraftComment,
    DraftState,
    Explanation,
    Finding,
    FindingState,
    Job,
    JobStatus,
    PostedReview,
    PrSnapshot,
    PrThread,
    PullRequest,
    RunStatus,
)
from prwb.pipeline.analysis import agent_facts
from prwb.review.categories import CATEGORIES
from prwb.review.verdict import FindingFacts, heading_states


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def latest_run(session: Session, pr_id: int, *, done_only: bool = False) -> AnalysisRun | None:
    query = select(AnalysisRun).where(AnalysisRun.pr_id == pr_id)
    if done_only:
        query = query.where(AnalysisRun.status == RunStatus.DONE)
    return session.scalar(query.order_by(AnalysisRun.id.desc()).limit(1))


def latest_snapshot(session: Session, pr_id: int) -> PrSnapshot | None:
    return session.scalar(
        select(PrSnapshot).where(PrSnapshot.pr_id == pr_id).order_by(PrSnapshot.id.desc()).limit(1)
    )


def review_snapshot(session: Session, pr_id: int) -> PrSnapshot | None:
    """The snapshot everything the user sees and posts belongs to.

    That is the snapshot of the latest finished analysis, so a re-analysis in progress does not
    swap the diff and drafts under the user (posting uses the same rule). Before any analysis has
    finished, the newest snapshot, so the diff can be read early.
    """
    done = latest_run(session, pr_id, done_only=True)
    if done is not None and done.snapshot_id is not None:
        return session.get(PrSnapshot, done.snapshot_id)
    return latest_snapshot(session, pr_id)


def active_jobs(session: Session) -> dict[int, str]:
    """Run id -> job type, for queued or running jobs."""
    jobs = session.scalars(select(Job).where(Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])))
    return {int(j.payload.get("run_id", 0)): j.type for j in jobs}


def queue_positions(session: Session) -> dict[int, int]:
    """Run id -> 1-based place in the queue, for analyses still waiting."""
    waiting = session.scalars(
        select(Job).where(Job.status == JobStatus.QUEUED, Job.type == "analyse").order_by(Job.id)
    )
    return {int(j.payload.get("run_id", 0)): index for index, j in enumerate(waiting, start=1)}


def run_view(run: AnalysisRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "id": run.id,
        "status": run.status.value,
        "stage": run.stage,
        "error": run.error,
        "verdict": run.verdict.value if run.verdict else None,
        "verdict_reason": run.verdict_reason,
        "summary": run.summary,
        "cost_usd": round(run.cost_usd, 4),
        "created_at": _time(run.created_at),
        "finished_at": _time(run.finished_at),
    }


def pr_summary(
    pr: PullRequest, run: AnalysisRun | None, job: str | None, queue_position: int | None = None
) -> dict[str, Any]:
    return {
        "id": pr.id,
        "repo": pr.repo.full_name,
        "number": pr.number,
        "url": pr.url,
        "title": pr.title,
        "author": pr.author,
        "state": pr.state,
        "draft": pr.draft,
        "my_status": pr.my_status.value,
        "verdict": pr.verdict.value if pr.verdict else None,
        "severity_counts": pr.severity_counts,
        "risk_score": int(pr.risk_score) if pr.risk_score is not None else None,
        "queue_position": queue_position,
        "ci_status": pr.ci_status,
        "additions": pr.additions,
        "deletions": pr.deletions,
        "changed_files": pr.changed_files,
        "updated_at": _time(pr.updated_at),
        "run": run_view(run),
        "job": job,
    }


def list_prs(session: Session) -> list[dict[str, Any]]:
    jobs = active_jobs(session)
    positions = queue_positions(session)
    result = []
    for pr in session.scalars(select(PullRequest).order_by(PullRequest.updated_at.desc())):
        run = latest_run(session, pr.id)
        result.append(
            pr_summary(
                pr,
                run,
                jobs.get(run.id) if run else None,
                positions.get(run.id) if run else None,
            )
        )
    return result


def finding_view(finding: Finding) -> dict[str, Any]:
    return {
        "id": finding.id,
        "category": finding.category,
        "severity": finding.severity.value,
        "confidence": finding.confidence_tier.value,
        "confidence_basis": finding.confidence_basis,
        "title": finding.title,
        "why_it_matters": finding.why_it_matters,
        "detail": finding.detail,
        "path": finding.path,
        "side": finding.side.value if finding.side else None,
        "start_line": finding.start_line,
        "end_line": finding.end_line,
        "in_diff": finding.in_diff,
        "anchor_status": finding.anchor_status.value,
        "evidence": finding.evidence,
        "assumptions": finding.assumptions,
        "suggested_fix": finding.suggested_fix,
        "sources": finding.sources,
        "state": finding.state.value,
    }


def thread_view(thread: PrThread) -> dict[str, Any]:
    return {
        "id": thread.github_id,
        "in_reply_to_id": thread.in_reply_to_id,
        "author": thread.author,
        "path": thread.path,
        "side": thread.side.value if thread.side else None,
        "line": thread.line,
        "start_line": thread.start_line,
        "original_line": thread.original_line,
        "body": thread.body,
        "html_url": thread.html_url,
        "created_at": _time(thread.created_at_github),
    }


def draft_view(draft: DraftComment) -> dict[str, Any]:
    return {
        "id": draft.id,
        "source_finding_id": draft.source_finding_id,
        "origin": draft.origin.value,
        "path": draft.path,
        "side": draft.side.value if draft.side else None,
        "start_line": draft.start_line,
        "end_line": draft.end_line,
        "generated_body": draft.generated_body,
        "body": draft.current_body,
        "edited": draft.current_body != draft.generated_body,
        "suggestion_code": draft.suggestion_code,
        "severity": draft.severity.value if draft.severity else None,
        "category": draft.category,
        "state": draft.state.value,
    }


def explanation_view(session: Session, run: AnalysisRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    explanation = session.scalar(select(Explanation).where(Explanation.run_id == run.id))
    if explanation is None:
        return None
    return {
        "why": explanation.why,
        "how": explanation.how,
        "walkthrough": explanation.walkthrough,
        "error": explanation.error,
    }


def agent_view(agent: AgentRun) -> dict[str, Any]:
    return {
        "slug": agent.agent_slug,
        "status": agent.status.value,
        "required": agent.required,
        "error": agent.error,
        "selection_reason": agent.selection_reason,
        "categories_checked": agent.categories_checked,
        "files_examined": agent.files_examined,
        "files_skipped": agent.files_skipped,
        "cost_usd": round(agent.cost_usd, 4),
    }


def pr_detail(session: Session, pr: PullRequest) -> dict[str, Any]:
    jobs = active_jobs(session)
    run = latest_run(session, pr.id)
    done = latest_run(session, pr.id, done_only=True)
    snapshot = review_snapshot(session, pr.id)
    findings = list(done.findings) if done else []
    agents = list(done.agent_runs) if done else []
    states = heading_states(
        [
            FindingFacts(f.category, f.severity, f.confidence_tier, f.state, f.title)
            for f in findings
        ],
        [agent_facts(a) for a in agents],
    )
    drafts: list[DraftComment] = []
    if snapshot is not None:
        drafts = list(
            session.scalars(
                select(DraftComment)
                .where(
                    DraftComment.pr_id == pr.id,
                    DraftComment.snapshot_id == snapshot.id,
                    DraftComment.state != DraftState.DISCARDED,
                )
                .order_by(DraftComment.path, DraftComment.start_line, DraftComment.id)
            )
        )
    posted = session.scalars(
        select(PostedReview).where(PostedReview.pr_id == pr.id).order_by(PostedReview.id.desc())
    )
    return {
        "pr": {
            **pr_summary(pr, run, jobs.get(run.id) if run else None),
            "body": pr.body,
            "base_ref": pr.base_ref,
            "head_ref": pr.head_ref,
            "head_sha": pr.head_sha,
            "last_reviewed_sha": pr.last_reviewed_sha,
            "review_body": pr.review_body,
        },
        "done_run": run_view(done),
        "explanation": explanation_view(session, done),
        "risk": [
            {"reason": part.reason, "points": part.points}
            for part in risk_parts(
                snapshot.signals if snapshot else {},
                [f.severity.value for f in findings if f.state is FindingState.OPEN],
            )
        ],
        "snapshot": {
            "id": snapshot.id,
            "head_sha": snapshot.head_sha,
            "merge_base_sha": snapshot.merge_base_sha,
            "signals": snapshot.signals,
            "stats": snapshot.stats,
        }
        if snapshot
        else None,
        "headings": [
            {
                "slug": slug,
                "label": label,
                "state": states[slug].state,
                "reason": states[slug].reason,
                "finding_count": states[slug].finding_count,
                "files_examined": states[slug].files_examined,
            }
            for slug, label in CATEGORIES.items()
        ],
        "agents": [agent_view(a) for a in agents],
        "findings": [finding_view(f) for f in findings],
        "threads": [thread_view(t) for t in pr.threads],
        "drafts": [draft_view(d) for d in drafts],
        "posted_reviews": [
            {
                "id": p.id,
                "event": p.event.value,
                "html_url": p.html_url,
                "head_sha": p.head_sha,
                "posted_at": _time(p.posted_at),
                "comment_count": len(p.comments),
            }
            for p in posted
        ],
    }
