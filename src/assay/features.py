"""Features: several PRs reviewed as one change (the change sets of assay.groups).

A feature is a change set with a name and a focus note. Its PRs are analysed on their own, as
any PR, with the feature's note and a digest of the other PRs in their context
(pipeline.feature_context). On top of that, this module keeps the feature consistent:

- Cross-checks. The contract agent compares a PR with the other PRs as they were when it ran;
  each run records them (its "linked_basis"). Once no PR of the feature is being analysed,
  every PR whose record no longer matches gets a cross-check: a run that keeps everything and
  runs the contract agent again (pipeline.incremental.LINKED_MODE). While other PRs are still
  being analysed the contract agent waits rather than check against half the feature.
- The overview. Once every PR is analysed and cross-checked, one model call writes what the
  feature does end to end, the order to merge and deploy the PRs, the flow across services,
  and the risks between PRs. It is kept on the group with the runs it was written from, and
  written again when any PR's analysis changes.

Nothing here posts anything: drafts and reviews stay per PR, posted from each PR's page.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.agent_registry import load_agents
from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    DraftComment,
    DraftState,
    Explanation,
    Finding,
    FindingState,
    Job,
    JobStatus,
    PrGroup,
    PullRequest,
    RunStatus,
    Verdict,
)
from assay.db.types import utcnow
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.analysis import queue_analysis
from assay.pipeline.common import latest_run, review_snapshot
from assay.pipeline.feature_context import (
    NOTE_MAX_CHARS,
    done_run,
    feature_label,
    group_for,
    linked_basis,
    members_of,
)
from assay.pipeline.specialists import CONTRACT_SLUG
from assay.review.prompts import FEATURE_OVERVIEW
from assay.review.schema import FEATURE_OVERVIEW_SCHEMA, FeatureOverviewOutput
from assay.services import Services
from assay.web.views import active_jobs, draft_view, finding_view, pr_summary, queue_positions

log = logging.getLogger(__name__)

OVERVIEW_JOB: Final = "feature-overview"
_ACTIVE: Final = (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.WAITING)
_VERDICT_RANK: Final = {Verdict.NEEDS_CHANGES: 0, Verdict.CAREFUL_LOOK: 1, Verdict.SAFE: 2}
_FINDINGS_PER_PR: Final = 12
_FILES_PER_PR: Final = 40


def _active(session: Session, pr_id: int) -> bool:
    return (
        session.scalar(
            select(AnalysisRun.id)
            .where(AnalysisRun.pr_id == pr_id, AnalysisRun.status.in_(_ACTIVE))
            .limit(1)
        )
        is not None
    )


def _contract_runs(session: Session, pr: PullRequest) -> bool:
    """Whether the contract agent would run on this PR: enabled and not removed by you."""
    if CONTRACT_SLUG in pr.agent_overrides.get("remove", []):
        return False
    agent = next((a for a in load_agents(session) if a.slug == CONTRACT_SLUG), None)
    return agent is not None and agent.enabled


def needs_cross_check(session: Session, pr: PullRequest) -> bool:
    """The PR's last analysis compared it with other PRs that have changed since."""
    run = done_run(session, pr.id)
    if run is None or not _contract_runs(session, pr):
        return False
    basis = linked_basis(session, pr.id)
    return bool(basis) and run.config.get("linked_basis") != basis


def overview_basis(session: Session, members: list[PullRequest]) -> list[int]:
    """The finished runs an overview is written from, by PR."""
    runs = [done_run(session, pr.id) for pr in members]
    return sorted(run.id for run in runs if run is not None)


def _overview_queued(session: Session, group_id: int) -> bool:
    jobs = session.scalars(
        select(Job).where(
            Job.type == OVERVIEW_JOB, Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
        )
    )
    return any(int(job.payload.get("group_id", 0)) == group_id for job in jobs)


def coordinate(session: Session, services: Services, group: PrGroup) -> list[int]:
    """Queue what the feature needs now: cross-checks, else the overview. Returns the runs
    queued. Nothing happens while any PR of the feature is being analysed."""
    members = members_of(session, group)
    if len(members) < 2 or any(_active(session, pr.id) for pr in members):
        return []
    queued = [
        queue_analysis(session, services, pr, cross_check=True).id
        for pr in members
        if needs_cross_check(session, pr)
    ]
    if queued:
        return queued
    basis = overview_basis(session, members)
    if (
        len(basis) == len(members)
        and group.overview.get("basis") != basis
        and not _overview_queued(session, group.id)
    ):
        session.add(Job(type=OVERVIEW_JOB, payload={"group_id": group.id}))
    return []


def coordinate_pr(services: Services, pr_id: int) -> None:
    """After a PR's analysis ends (or it joins a feature): see what its feature needs."""
    with session_scope(services.sessions) as session:
        group = group_for(session, pr_id)
        if group is not None:
            coordinate(session, services, group)
    services.events.bump()


def coordinate_run(services: Services, run_id: int) -> None:
    with services.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        pr_id = run.pr_id if run is not None else None
    if pr_id is not None:
        coordinate_pr(services, pr_id)


# --- the overview -----------------------------------------------------------------------------


def _label(pr: PullRequest) -> str:
    return f"{pr.repo.full_name}#{pr.number}"


def _member_material(session: Session, pr: PullRequest) -> dict[str, Any]:
    run = done_run(session, pr.id)
    item: dict[str, Any] = {
        "pr": _label(pr),
        "repository": pr.repo.full_name,
        "title": pr.title,
        "branches": f"{pr.head_ref} -> {pr.base_ref}",
        "description": pr.body[:3000],
    }
    if run is None:
        return {**item, "analysed": False}
    explanation = session.scalar(select(Explanation).where(Explanation.run_id == run.id))
    snapshot = review_snapshot(session, pr.id)
    open_findings = [f for f in run.findings if f.state is FindingState.OPEN]
    files = list(snapshot.files) if snapshot is not None else []
    return {
        **item,
        "analysed": True,
        "summary": run.summary or "",
        "why": explanation.why if explanation is not None else "",
        "how": explanation.how if explanation is not None else "",
        "verdict": run.verdict.value if run.verdict else None,
        "changed_files": [
            str(f.get("new_path") or f.get("old_path")) for f in files[:_FILES_PER_PR]
        ],
        "open_findings": [
            {"severity": f.severity.value, "title": f.title, "path": f.path}
            for f in open_findings
            if f.related is None
        ][:_FINDINGS_PER_PR],
        "contract_findings": [
            {
                "severity": f.severity.value,
                "title": f.title,
                "why_it_matters": f.why_it_matters,
                "other_side": (f.related or {}).get("repo"),
            }
            for f in open_findings
            if f.related is not None
        ],
    }


def write_overview(services: Services, group_id: int) -> None:
    """One call that writes the feature overview; a failure is kept as the overview's error."""
    with services.sessions() as session:
        group = session.get(PrGroup, group_id)
        if group is None:
            return
        members = members_of(session, group)
        basis = overview_basis(session, members)
        items = [_member_material(session, pr) for pr in members]
        material = {
            "feature": feature_label(group, members),
            "relation": group.relation,
            "pull_requests": items,
        }
    request = LlmRequest(
        purpose="feature-overview",
        model=services.model("specialist"),
        system=[SystemBlock(FEATURE_OVERVIEW)],
        user=json.dumps(material, indent=1),
        schema=FEATURE_OVERVIEW_SCHEMA,
        max_tokens=12000,
        effort="medium",
        run_id=None,
    )
    overview: dict[str, Any] = {"basis": basis, "written_at": utcnow().isoformat()}
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        overview["error"] = str(exc)
    else:
        if result.refused or result.data is None:
            overview["error"] = "the model declined to write the overview"
        else:
            output = FeatureOverviewOutput.model_validate(result.data)
            labels = {str(m["pr"]) for m in items}
            overview |= {
                "summary": output.summary.strip(),
                "order": [s.model_dump() for s in output.order if s.pr in labels],
                "flow": [s.model_dump() for s in output.flow if s.what.strip()],
                "risks": [
                    {"text": r.text, "prs": [p for p in r.prs if p in labels]}
                    for r in output.risks
                    if r.text.strip()
                ],
            }
    with session_scope(services.sessions) as session:
        group = session.get(PrGroup, group_id)
        if group is not None:
            group.overview = overview
    services.events.bump()


# --- views ------------------------------------------------------------------------------------


def worst_verdict(verdicts: list[Verdict | None]) -> str | None:
    known = [v for v in verdicts if v is not None]
    if not known:
        return None
    return min(known, key=lambda v: _VERDICT_RANK[v]).value


def _drafts(session: Session, pr: PullRequest) -> list[DraftComment]:
    snapshot = review_snapshot(session, pr.id)
    if snapshot is None:
        return []
    return list(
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


def _contract_findings(session: Session, pr: PullRequest) -> list[Finding]:
    run = done_run(session, pr.id)
    if run is None:
        return []
    return [f for f in run.findings if f.related is not None and f.state is FindingState.OPEN]


def overview_view(session: Session, group: PrGroup, members: list[PullRequest]) -> dict[str, Any]:
    stored = group.overview or {}
    return {
        "summary": str(stored.get("summary") or ""),
        "order": list(stored.get("order") or []),
        "flow": list(stored.get("flow") or []),
        "risks": list(stored.get("risks") or []),
        "error": stored.get("error"),
        "written_at": stored.get("written_at"),
        # Written from runs that are no longer each PR's latest.
        "stale": bool(stored) and stored.get("basis") != overview_basis(session, members),
        "writing": _overview_queued(session, group.id),
    }


def feature_detail(session: Session, group: PrGroup) -> dict[str, Any]:
    jobs = active_jobs(session)
    positions = queue_positions(session)
    members = members_of(session, group)
    views: list[dict[str, Any]] = []
    cross: list[dict[str, Any]] = []
    for pr in members:
        run = latest_run(session, pr.id)
        done = done_run(session, pr.id)
        drafts = _drafts(session, pr)
        views.append(
            {
                **pr_summary(
                    pr,
                    run,
                    jobs.get(run.id) if run else None,
                    positions.get(run.id) if run else None,
                ),
                "summary": done.summary if done is not None else None,
                "verdict_reason": done.verdict_reason if done is not None else None,
                "review_note": pr.review_note,
                "needs_cross_check": needs_cross_check(session, pr),
                "review_body": pr.review_body,
                "drafts": [draft_view(d) for d in drafts],
            }
        )
        for finding in _contract_findings(session, pr):
            cross.append({**finding_view(finding), "pr_id": pr.id, "pr_label": _label(pr)})
    analysed = [pr for pr in members if done_run(session, pr.id) is not None]
    return {
        "id": group.id,
        "name": group.name,
        "label": feature_label(group, members),
        "note": group.note,
        "relation": group.relation,
        "formed_by": group.formed_by,
        "created_at": group.created_at.isoformat(),
        "verdict": worst_verdict([pr.verdict for pr in members]),
        "risk_score": max(
            (int(pr.risk_score) for pr in members if pr.risk_score is not None), default=None
        ),
        "counts": {
            "members": len(members),
            "analysed": len(analysed),
            "running": sum(1 for pr in members if _active(session, pr.id)),
            "needs_changes": sum(1 for pr in members if pr.verdict is Verdict.NEEDS_CHANGES),
        },
        "members": views,
        "cross_findings": cross,
        "overview": overview_view(session, group, members),
    }


def set_details(group: PrGroup, *, name: str | None, note: str | None) -> None:
    if name is not None:
        group.name = name.strip()[:200]
    if note is not None:
        group.note = note.strip()[:NOTE_MAX_CHARS]


def list_features(session: Session) -> list[dict[str, Any]]:
    """Every feature, newest first, with enough to pick one."""
    out: list[dict[str, Any]] = []
    for group in session.scalars(select(PrGroup).order_by(PrGroup.id.desc())):
        members = members_of(session, group)
        out.append(
            {
                "id": group.id,
                "label": feature_label(group, members),
                "member_count": len(members),
            }
        )
    return out
