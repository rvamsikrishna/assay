"""Read models for the API: plain dicts built from the database."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from assay.agent_registry import agent_names
from assay.analysis.risk import risk_parts
from assay.app_settings import repo_strictness
from assay.chat.conversation import chat_job_active, latest_conversation
from assay.db.models import (
    ACTIVE_RUN_STATUSES,
    Agent,
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    Diagram,
    DraftComment,
    DraftState,
    Explanation,
    Finding,
    FindingState,
    Job,
    JobStatus,
    LlmCall,
    PostedReview,
    PrSnapshot,
    PrThread,
    PullRequest,
    RunStatus,
)
from assay.db.types import utcnow
from assay.follow_up.ledger import (
    CommentState,
    comment_states,
    counts,
    new_since_review,
    readiness,
)
from assay.follow_up.points import points_view, recent_points
from assay.groups import group_members
from assay.outcomes import comment_view
from assay.pipeline.analysis import SECRET_AGENT, STAGES, agent_facts
from assay.pipeline.common import latest_run, review_snapshot
from assay.pipeline.diagram import attach_findings
from assay.pipeline.feature_context import feature_label, group_for, kind_of, members_of
from assay.pipeline.grouping import GROUPING_KEY, GROUPS_KEY
from assay.pipeline.pause import paused_view
from assay.pipeline.verify import DECIDED, SPENDING_REASON, VERIFIER_SLUG
from assay.review.agents import REQUIRED_SLUGS
from assay.review.categories import CATEGORIES
from assay.review.checklists import label as checklist_label
from assay.review.strictness import Strictness, strictness
from assay.review.verdict import FindingFacts, heading_states, risk_severities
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


def review_plan_view(run: AnalysisRun | None) -> dict[str, Any] | None:
    """The run's review plan (pipeline.planning): its summary and risk points, or why it has
    none. None for runs from before plans. The summary and risks are model text."""
    plan = (run.config or {}).get("review_plan") if run is not None else None
    if not isinstance(plan, dict):
        return None
    written = bool(plan.get("written"))
    risks = plan.get("risks") if written else []
    return {
        "written": written,
        "level": str(plan.get("level") or ""),
        # Why Auto chose that level; empty when the level was chosen in settings.
        "auto": str(plan.get("auto") or ""),
        # Auto's choice of a stronger model for security and correctness on a risky PR.
        "deep": _deep_view(plan.get("deep")),
        "reason": str(plan.get("reason") or ""),
        "summary": str(plan.get("summary") or "") if written else "",
        "risks": [
            {
                "path": str(r.get("path", "")),
                "risk": str(r.get("risk", "")),
                "severity": str(r.get("severity", "medium")),
            }
            for r in (risks if isinstance(risks, list) else [])
            if isinstance(r, dict)
        ],
    }


def _deep_view(deep: object) -> dict[str, Any] | None:
    if not isinstance(deep, dict):
        return None
    return {
        "model": str(deep.get("model") or ""),
        "agents": [str(a) for a in deep.get("agents") or []],
        "reason": str(deep.get("reason") or ""),
    }


def stages_view(run: AnalysisRun) -> list[dict[str, Any]]:
    """Each stage of the run: done, running, pending, failed or skipped, with its times.

    `run.stage` is the last stage that finished; runs from before stage times have none.
    """
    stamps: dict[str, Any] = (run.config or {}).get("stages", {})
    last = STAGES.index(run.stage) if run.stage in STAGES else -1
    active = run.status in ACTIVE_RUN_STATUSES
    views: list[dict[str, Any]] = []
    for index, name in enumerate(STAGES):
        stamp = stamps.get(name) or {}
        started = bool(stamp.get("started_at"))
        if index <= last:
            state = "done"
        elif started and run.status is RunStatus.RUNNING:
            state = "running"
        elif active:
            state = "pending"
        elif started and run.status is RunStatus.FAILED:
            state = "failed"
        else:
            state = "skipped"
        views.append(
            {
                "name": name,
                "state": state,
                "started_at": stamp.get("started_at"),
                "finished_at": stamp.get("finished_at") if state == "done" else None,
            }
        )
    return views


def run_progress(session: Session, run: AnalysisRun) -> dict[str, int]:
    """Counts for the summary line of a running analysis: agents and verifications done."""
    planned = set((run.config or {}).get("agents", {}))
    rows = session.execute(
        select(AgentRun.agent_slug, AgentRun.status).where(AgentRun.run_id == run.id)
    ).all()
    agents_done = sum(1 for slug, status in rows if slug in planned and status.finished)
    verifications = session.scalars(select(Finding.verification).where(Finding.run_id == run.id))
    verify_done = sum(
        1 for v in verifications if v.get("status") in DECIDED or v.get("reason") == SPENDING_REASON
    )
    return {
        "agents_done": agents_done,
        "agents_total": len(planned),
        "verify_done": verify_done,
        "verify_total": int((run.config or {}).get("verify_total", 0)),
    }


def live_cost(session: Session, run_id: int) -> float:
    """What the run's model calls have cost so far."""
    total = session.scalar(
        select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(LlmCall.run_id == run_id)
    )
    return float(total or 0.0)


def token_counts(input_: int, output: int, cache_read: int, cache_write: int) -> dict[str, int]:
    """Token counts as the API shows them: input is the part not read from or written to the
    cache, so the four add up to everything the calls sent and received."""
    counts = {
        "input": int(input_),
        "output": int(output),
        "cache_read": int(cache_read),
        "cache_write": int(cache_write),
    }
    return {**counts, "total": sum(counts.values())}


def run_tokens(session: Session, run_id: int) -> tuple[dict[str, Any], dict[int, dict[str, int]]]:
    """The tokens a run's model calls used: in all and per model, and per agent run. Calls
    outside an agent (triage, merge, verdict and the like) count only in the totals."""
    rows = session.execute(
        select(
            LlmCall.agent_run_id,
            LlmCall.model,
            func.sum(LlmCall.input_tokens),
            func.sum(LlmCall.output_tokens),
            func.sum(LlmCall.cache_read_tokens),
            func.sum(LlmCall.cache_write_tokens),
        )
        .where(LlmCall.run_id == run_id)
        .group_by(LlmCall.agent_run_id, LlmCall.model)
    ).all()
    total = [0, 0, 0, 0]
    per_model: dict[str, list[int]] = {}
    per_agent: dict[int, list[int]] = {}
    for agent_run_id, model, *sums in rows:
        values = [int(v or 0) for v in sums]
        buckets = [total, per_model.setdefault(str(model), [0, 0, 0, 0])]
        if agent_run_id is not None:
            buckets.append(per_agent.setdefault(agent_run_id, [0, 0, 0, 0]))
        for bucket in buckets:
            for i, value in enumerate(values):
                bucket[i] += value
    by_model = [
        {"model": model, **token_counts(*v)}
        for model, v in sorted(per_model.items(), key=lambda item: -sum(item[1]))
    ]
    usage = {**token_counts(*total), "by_model": by_model}
    return usage, {agent_id: token_counts(*v) for agent_id, v in per_agent.items()}


def run_view(run: AnalysisRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    session = object_session(run)
    # The total is written when the run finishes; until then it is the sum of calls so far.
    cost = run.cost_usd
    if run.status is not RunStatus.DONE and session is not None:
        cost = live_cost(session, run.id)
    running = run.status is RunStatus.RUNNING and session is not None
    return {
        "id": run.id,
        "status": run.status.value,
        "stage": run.stage,
        "error": run.error,
        "verdict": run.verdict.value if run.verdict else None,
        "verdict_reason": run.verdict_reason,
        "summary": run.summary,
        "cost_usd": round(cost, 4),
        "stages": stages_view(run),
        "progress": run_progress(session, run) if running and session is not None else None,
        "estimate": (run.config or {}).get("estimate"),
        "cost_cap": (run.config or {}).get("cost_cap"),
        "cap_reached": bool((run.config or {}).get("cap_reached")),
        "paused": paused_view(run),
        "incremental": incremental_view((run.config or {}).get("incremental")),
        "tracking": tracking_view((run.config or {}).get("tracking")),
        "groups": groups_view(run),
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
        "review_note": pr.review_note,
        "feature": feature_brief(pr),
        "follow_up": follow_up_brief(pr),
    }


def follow_up_brief(pr: PullRequest) -> dict[str, Any] | None:
    """Your posted comments in numbers, for the list: None before you post any."""
    session = object_session(pr)
    states = comment_states(session, pr.id) if session is not None else []
    if not states:
        return None
    return {**counts(states), "status": (pr.follow_up or {}).get("status")}


def comment_state_view(state: CommentState) -> dict[str, Any]:
    comment, finding = state.comment, state.finding
    reviewer = (state.reviewer or "").lower()
    return {
        "id": comment.id,
        "review_id": state.review.id,
        "posted_at": _time(state.review.posted_at),
        "path": comment.path,
        "side": comment.side.value,
        "line": comment.line,
        "start_line": comment.start_line,
        "html_url": comment.html_url,
        "body": comment.body,
        "status": state.status,
        "reason": state.reason,
        "severity": finding.severity.value if finding is not None else None,
        "finding_id": finding.id if finding is not None else None,
        "settled": comment.settled,
        "replies": [
            {
                "id": t.github_id,
                "author": t.author,
                "body": t.body,
                "html_url": t.html_url,
                "created_at": _time(t.created_at_github),
                "from_you": bool(reviewer) and t.author.lower() == reviewer,
            }
            for t in state.replies
        ],
        "reply_waiting": state.reply_waiting,
        "reply_unchecked": state.reply_unchecked,
        "reply_check": comment.reply_check,
        "my_replies": [
            {
                "id": r.id,
                "body": r.body,
                "state": r.state,
                "html_url": r.html_url,
                "posted_at": _time(r.posted_at),
            }
            for r in comment.replies_drafted
            if r.state != "discarded"
        ],
    }


def follow_up_view(session: Session, pr: PullRequest, done: AnalysisRun | None) -> dict[str, Any]:
    """The follow-up review on the PR page: your comments, what is new, and your points."""
    states = comment_states(session, pr.id)
    snapshot = session.get(PrSnapshot, done.snapshot_id) if done and done.snapshot_id else None
    analysed_head = snapshot.head_sha if snapshot is not None else None
    new = new_since_review(session, pr.id, done) if states else []
    return {
        "status": pr.follow_up,
        "counts": counts(states) if states else None,
        "readiness": readiness(pr, states, new, analysed_head),
        "new_since_review": [
            {
                "id": f.id,
                "title": f.title,
                "severity": f.severity.value,
                "confidence": f.confidence_tier.value,
                "path": f.path,
                "start_line": f.start_line,
            }
            for f in new
        ],
        "comments": [comment_state_view(s) for s in states],
        "points": [points_view(p) for p in recent_points(session, pr.id)],
    }


def feature_brief(pr: PullRequest) -> dict[str, Any] | None:
    """The feature the PR belongs to (assay.features), for the list and the PR page."""
    session = object_session(pr)
    group = group_for(session, pr.id) if session is not None else None
    if session is None or group is None:
        return None
    members = members_of(session, group)
    return {
        "id": group.id,
        "label": feature_label(group, members),
        "kind": kind_of(group),
        "member_count": len(members),
        "note": group.note,
    }


def feature_tab(pr: PullRequest, run: AnalysisRun | None) -> dict[str, Any]:
    """A PR of a feature, as the switcher above the feature and PR pages shows it."""
    return {
        "id": pr.id,
        "repo": pr.repo.full_name,
        "number": pr.number,
        "title": pr.title,
        "risk_score": int(pr.risk_score) if pr.risk_score is not None else None,
        "verdict": pr.verdict.value if pr.verdict else None,
        "status": run.status.value if run is not None else None,
    }


def feature_tabs(session: Session, pr: PullRequest) -> list[dict[str, Any]]:
    """The PRs of the PR's feature, in the feature's order; empty outside a feature."""
    group = group_for(session, pr.id)
    if group is None:
        return []
    return [
        feature_tab(member, latest_run(session, member.id)) for member in members_of(session, group)
    ]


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
        "dismiss_reason": finding.dismiss_reason,
        "shortlisted": finding.shortlisted,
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
        "claims": list((explanation.intent or {}).get("claims", [])),
        "beyond": list((explanation.intent or {}).get("beyond", [])),
        "error": explanation.error,
    }


_FIXED_NAMES = {SECRET_AGENT: "Secret scan", VERIFIER_SLUG: "Verifier"}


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
        "group_progress": group_progress(agent),
    }


def group_progress(agent: AgentRun) -> dict[str, int] | None:
    """For a large PR reviewed in groups: how many groups the agent has finished, of how
    many. None for a PR reviewed in one pack."""
    stored = agent.group_results or {}
    total = stored.get("total")
    if not isinstance(total, int) or total < 1:
        return None
    return {"done": min(len(stored.get("done") or {}), total), "total": total}


def groups_view(run: AnalysisRun) -> dict[str, Any] | None:
    """The groups a large PR was reviewed in (pipeline.grouping), with their files and how
    they were chosen; None when it was reviewed in one pack. Labels may be model text."""
    config = run.config or {}
    stored = config.get(GROUPS_KEY)
    if not isinstance(stored, list) or not stored:
        return None
    grouping = config.get(GROUPING_KEY) or {}
    groups = []
    for item in stored:
        if not isinstance(item, dict):
            continue
        windows = item.get("windows") or []
        part = windows[0] if windows and isinstance(windows[0], dict) else None
        groups.append(
            {
                "label": str(item.get("label") or ""),
                "files": [str(p) for p in item.get("files") or []],
                "part": {"part": int(part["part"]), "parts": int(part["parts"])} if part else None,
            }
        )
    return {
        "method": str(grouping.get("method") or "rules"),
        "reason": str(grouping.get("reason") or ""),
        "groups": groups,
    }


def _elapsed(agent: AgentRun, now: datetime) -> float | None:
    if agent.started_at is None:
        return None
    end = agent.finished_at or now
    return round(max(0.0, (end - agent.started_at).total_seconds()), 1)


def live_agents(session: Session, run: AnalysisRun | None) -> list[dict[str, Any]]:
    """The latest run's agents as they stand, queued and running ones too, with times,
    models, cost and tokens so far, and their latest steps."""
    if run is None:
        return []
    names = agent_names(session)
    overrides: dict[str, str | None] = dict(
        session.execute(select(Agent.slug, Agent.model_override)).all()
    )
    models = (run.config or {}).get("models", {})
    spent: dict[int, dict[str, Any]] = {}
    calls = session.execute(
        select(
            LlmCall.agent_run_id,
            LlmCall.model,
            LlmCall.cost_usd,
            LlmCall.input_tokens,
            LlmCall.output_tokens,
            LlmCall.cache_read_tokens,
            LlmCall.cache_write_tokens,
        )
        .where(LlmCall.run_id == run.id)
        .order_by(LlmCall.id)
    )
    for agent_run_id, model, cost, tokens_in, tokens_out, cache_read, cache_write in calls:
        if agent_run_id is None:
            continue
        entry = spent.setdefault(
            agent_run_id, {"by_model": {}, "cost": 0.0, "input": 0, "output": 0}
        )
        by_model = entry["by_model"]
        by_model[model] = by_model.get(model, 0.0) + float(cost or 0.0)
        # The model that did most of the work. An agent's calls can run in parallel (the
        # verifier's checks), so "the latest call" would depend on which finished first.
        entry["model"] = max(by_model, key=lambda m: by_model[m])
        entry["cost"] += float(cost or 0.0)
        entry["input"] += int(tokens_in or 0) + int(cache_read or 0) + int(cache_write or 0)
        entry["output"] += int(tokens_out or 0)
    now = utcnow()
    views: list[dict[str, Any]] = []
    for agent in run.agent_runs:
        entry = spent.get(agent.id, {})
        if agent.agent_slug == VERIFIER_SLUG:
            planned_model = models.get("verifier")
        elif agent.agent_slug == SECRET_AGENT or agent.status is AgentRunStatus.SKIPPED:
            planned_model = None
        else:
            planned_model = overrides.get(agent.agent_slug) or models.get("review")
        activity = [dict(line) for line in agent.activity or []]
        views.append(
            {
                **agent_view(agent, names),
                # The row's cost is written when the agent finishes; until then, calls so far.
                "cost_usd": round(
                    agent.cost_usd if agent.status.finished else entry.get("cost", 0.0), 4
                ),
                "started_at": _time(agent.started_at),
                "finished_at": _time(agent.finished_at),
                "elapsed_seconds": _elapsed(agent, now),
                "model": entry.get("model") or planned_model,
                "input_tokens": entry.get("input", 0),
                "output_tokens": entry.get("output", 0),
                "activity": activity,
                "latest_activity": activity[-1]["text"] if activity else None,
            }
        )
    return views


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
    level = strictness(repo_strictness(session, pr.repo))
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
    usage, agent_tokens = run_tokens(session, done.id) if done else (None, {})
    no_tokens = token_counts(0, 0, 0, 0)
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
        # The tokens of the finished analysis whose cost the header shows.
        "token_usage": usage,
        "repo_id": pr.repo_id,
        "feature_members": feature_tabs(session, pr),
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
        "review_plan": review_plan_view(done),
        "explanation": explanation_view(session, done),
        "diagram": diagram_view(session, done, findings),
        "risk": [
            {"reason": part.reason, "points": part.points}
            for part in risk_parts(
                snapshot.signals if snapshot else {},
                risk_severities(findings),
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
        "agents": [
            {**agent_view(a, names), "tokens": agent_tokens.get(a.id, no_tokens)} for a in agents
        ],
        # The latest run's agents, live while it runs; the same as `agents` once it is done.
        "live_agents": live_agents(session, run),
        "merge": (done.config or {}).get("merge") if done else None,
        "findings": [finding_view(f, level) for f in findings],
        "linked_findings": linked_findings(session, pr.id),
        "strictness": level.to_json(),
        "threads": [thread_view(t) for t in pr.threads],
        "drafts": [draft_view(d) for d in drafts],
        "follow_up": follow_up_view(session, pr, done),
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
