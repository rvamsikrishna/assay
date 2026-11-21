"""Read models for the API: plain dicts built from the database."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.agent_registry import agent_names
from assay.analysis.risk import risk_parts
from assay.chat.conversation import chat_job_active, latest_conversation
from assay.db.models import (
    AgentRun,
    AnalysisRun,
    Diagram,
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
)
from assay.groups import group_members
from assay.outcomes import comment_view
from assay.pipeline.analysis import SECRET_AGENT, agent_facts
from assay.pipeline.common import latest_run, review_snapshot
from assay.pipeline.diagram import attach_findings
from assay.review.agents import REQUIRED_SLUGS
from assay.review.categories import CATEGORIES
from assay.review.checklists import label as checklist_label
from assay.review.strictness import Strictness, strictness
from assay.review.verdict import FindingFacts, heading_states
from assay.rules import describe


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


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


def incremental_view(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    """A re-analysis: what it reviewed again and what it kept from the run it built on."""
    if not plan:
        return None
    return {
        "baseline_run_id": plan["baseline_run_id"],
        "changed": list(plan.get("changed", [])),
        "unchanged_count": len(plan.get("unchanged", [])),
    }


def tracking_view(tracking: dict[str, Any] | None) -> dict[str, int] | None:
    """How this run's findings compare with the run before: counts only."""
    if not tracking:
        return None
    return {key: int(tracking.get(key, 0)) for key in ("new", "still_open", "fixed", "rechecked")}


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
        "estimate": (run.config or {}).get("estimate"),
        "cost_cap": (run.config or {}).get("cost_cap"),
        "cap_reached": bool((run.config or {}).get("cap_reached")),
        "incremental": incremental_view((run.config or {}).get("incremental")),
        "tracking": tracking_view((run.config or {}).get("tracking")),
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
        "priority": pr.priority.value,
        "due_on": pr.due_on.isoformat() if pr.due_on else None,
        "tags": pr.tags,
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
        "update": update_view(pr.update_info),
        "checked_at": _time(pr.checked_at),
        "check_error": pr.check_error,
        "intake_at": _time(pr.intake_at),
    }


def update_view(info: dict[str, Any] | None, *, full: bool = False) -> dict[str, Any] | None:
    """What changed on GitHub since the last analysis (see assay.updates). The dashboard gets
    the summary; the PR page also gets the commits and the range-diff."""
    if not info:
        return None
    range_diff = info.get("range_diff")
    view: dict[str, Any] = {
        "kind": info["kind"],
        "from_head": info["from_head"],
        "to_head": info["to_head"],
        "from_base_ref": info.get("from_base_ref"),
        "to_base_ref": info.get("to_base_ref"),
        "base_moved": bool(info.get("base_moved")),
        "commit_count": len(info.get("commits", [])),
        "commit_count_capped": bool(info.get("commit_count_capped")),
        "file_count": int(info.get("file_count", 0)),
        "range_diff_counts": range_diff["counts"] if range_diff else None,
        "detected_at": info.get("detected_at"),
    }
    if full:
        view["commits"] = list(info.get("commits", []))
        view["files"] = list(info.get("files", []))
        view["range_diff"] = range_diff
    return view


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


def finding_view(finding: Finding, level: Strictness | None = None) -> dict[str, Any]:
    return {
        # Hidden by the repository's strictness unless the reviewer asks to see it.
        "below_strictness": level is not None
        and not level.shows(finding.severity, finding.confidence_tier),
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
        "verification": finding.verification,
        "related": finding.related,
        "state": finding.state.value,
        # The dismissal rule that hid it, or matched it but left a confirmed high finding shown.
        "rule": {"id": finding.rule.id, "description": describe(finding.rule)}
        if finding.rule is not None
        else None,
        # Re-analysis: new, still_open or fixed since the run it built on (pipeline.tracking).
        "change": finding.change,
        "change_reason": finding.change_reason,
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
        "outdated_reason": draft.outdated_reason,
    }


def _answer_text(content: list[Any]) -> str:
    """Text after the last fallback block, as in the gateway: earlier text was declined."""
    start = 0
    for index, block in enumerate(content):
        if isinstance(block, dict) and block.get("type") == "fallback":
            start = index + 1
    return "".join(
        str(b.get("text", ""))
        for b in content[start:]
        if isinstance(b, dict) and b.get("type") == "text"
    )


def chat_view(session: Session, pr_id: int) -> dict[str, Any]:
    """The latest conversation as the panel shows it: questions, activity, answers."""
    conversation = latest_conversation(session, pr_id)
    current = review_snapshot(session, pr_id)
    if conversation is None:
        return {
            "conversation_id": None,
            "items": [],
            "pending": False,
            "error": None,
            "stale": False,
        }
    items: list[dict[str, Any]] = []
    for message in conversation.messages:
        context = message.context or {}
        if message.role == "user" and "activity" in context:
            items += [{"kind": "activity", "text": text} for text in context["activity"]]
        elif message.role == "user":
            selection = {k: v for k, v in context.items() if k != "question"} or None
            items.append(
                {
                    "kind": "question",
                    "text": context.get("question") or _answer_text(message.content),
                    "context": selection,
                }
            )
        else:
            text = _answer_text(message.content)
            if text.strip():
                items.append(
                    {"kind": "answer", "text": text, "cost_usd": round(message.cost_usd, 4)}
                )
    snapshot = session.get(PrSnapshot, conversation.snapshot_id)
    return {
        "conversation_id": conversation.id,
        "items": items,
        "pending": chat_job_active(session, conversation.id),
        "error": conversation.error,
        "head_sha": snapshot.head_sha if snapshot else None,
        # Newer analysed code exists; the next question starts a fresh conversation.
        "stale": current is not None and current.id != conversation.snapshot_id,
        "cost_usd": round(sum(m.cost_usd for m in conversation.messages), 4),
    }


def diagram_view(
    session: Session, run: AnalysisRun | None, findings: list[Finding]
) -> dict[str, Any] | None:
    """The flow diagram, with each node's open findings attached by overlapping lines."""
    if run is None:
        return None
    diagram = session.scalar(select(Diagram).where(Diagram.run_id == run.id))
    if diagram is None:
        return None
    graph = attach_findings(diagram.graph, findings) if diagram.graph else {}
    return {
        "applicable": diagram.applicable,
        "reason": diagram.reason,
        "error": diagram.error,
        "nodes": graph.get("nodes", []),
        "edges": graph.get("edges", []),
        "dropped": graph.get("dropped", {}),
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


_FIXED_NAMES = {SECRET_AGENT: "Secret scan"}


def linked_findings(session: Session, pr_id: int) -> list[dict[str, Any]]:
    """Contract findings raised on a linked PR whose other side is in this one."""
    out: list[dict[str, Any]] = []
    for other in group_members(session, pr_id):
        run = latest_run(session, other.id, done_only=True)
        if run is None:
            continue
        for finding in run.findings:
            related = finding.related or {}
            if related.get("pr_id") == pr_id and finding.state is FindingState.OPEN:
                out.append(
                    {
                        **finding_view(finding),
                        "from_pr": {
                            "id": other.id,
                            "label": f"{other.repo.full_name}#{other.number}",
                            "title": other.title,
                        },
                    }
                )
    return out


def agent_view(agent: AgentRun, names: dict[str, str]) -> dict[str, Any]:
    return {
        "slug": agent.agent_slug,
        # Registry agents other than security and correctness can be added or removed per PR.
        "adjustable": agent.agent_slug in names and agent.agent_slug not in REQUIRED_SLUGS,
        "name": names.get(agent.agent_slug) or _FIXED_NAMES.get(agent.agent_slug, agent.agent_slug),
        "version": agent.agent_version,
        "status": agent.status.value,
        "required": agent.required,
        "error": agent.error,
        "selected_by": agent.selected_by,
        "selection_reason": agent.selection_reason,
        "categories_checked": agent.categories_checked,
        "files_examined": agent.files_examined,
        "files_skipped": agent.files_skipped,
        "files_carried": list(agent.files_carried),
        "carried_from_run_id": agent.carried_from_run_id,
        "cost_usd": round(agent.cost_usd, 4),
    }


def previous_head(session: Session, run: AnalysisRun | None) -> str | None:
    changes = (run.config or {}).get("changes") if run is not None else None
    if not changes:
        return None
    baseline = session.get(AnalysisRun, changes["baseline_run_id"])
    if baseline is None or baseline.snapshot_id is None:
        return None
    snapshot = session.get(PrSnapshot, baseline.snapshot_id)
    return snapshot.head_sha if snapshot is not None else None


def pr_detail(session: Session, pr: PullRequest) -> dict[str, Any]:
    jobs = active_jobs(session)
    run = latest_run(session, pr.id)
    done = latest_run(session, pr.id, done_only=True)
    snapshot = review_snapshot(session, pr.id)
    findings = list(done.findings) if done else []
    agents = list(done.agent_runs) if done else []
    level = strictness(pr.repo.strictness)
    names = agent_names(session)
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
            "update": update_view(pr.update_info, full=True),
            "review_body": pr.review_body,
            "agent_overrides": {
                "add": list(pr.agent_overrides.get("add", [])),
                "remove": list(pr.agent_overrides.get("remove", [])),
            },
        },
        "done_run": run_view(done),
        "repo_id": pr.repo_id,
        "context_used": {
            "conventions_read": list((done.config or {}).get("conventions_read", []))
            if done
            else [],
            "knowledge_notes": int((done.config or {}).get("knowledge_notes", 0)) if done else 0,
            "checklists_used": [
                checklist_label(str(n)) for n in (done.config or {}).get("checklists_used", [])
            ]
            if done
            else [],
        },
        "explanation": explanation_view(session, done),
        "diagram": diagram_view(session, done, findings),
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
            "paths": [f.get("new_path") or f.get("old_path") for f in snapshot.files],
            "signals": {k: v for k, v in snapshot.signals.items() if k != "call_sites"},
            "stats": snapshot.stats,
            "call_sites": snapshot.signals.get("call_sites", []),
            # The head the analysis before this one looked at, for "changes since".
            "previous_head_sha": previous_head(session, done),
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
        "agents": [agent_view(a, names) for a in agents],
        "merge": (done.config or {}).get("merge") if done else None,
        "findings": [finding_view(f, level) for f in findings],
        "linked_findings": linked_findings(session, pr.id),
        "strictness": level.to_json(),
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
                # Comments whose lines changed in later commits, as GitHub marks them.
                "outdated_count": sum(1 for c in p.comments if c.outdated),
                # What happened to each comment since (assay.outcomes).
                "comments": [comment_view(c) for c in p.comments],
            }
            for p in posted
        ],
    }
