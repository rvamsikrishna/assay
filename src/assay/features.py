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

A batch (the same change in several repositories, pipeline.feature_context) is coordinated the
same way; its cross-check looks for PRs that differ from the rest, and its overview says what
each PR changes and which ones stand out.

The feature page also joins the PRs' diagrams into one (feature_diagram): a lane per PR, linked
where the overview says a part of one PR's flow reaches a part of another's.

Nothing here posts anything: each PR gets its own review, posted from its page or all at once
from the feature page (github.posting.post_reviews).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.agent_registry import load_agents
from assay.analysis.context_pack import render_file_diff, skip_reason
from assay.app_settings import repo_strictness
from assay.db.engine import session_scope
from assay.db.models import (
    ACTIVE_RUN_STATUSES,
    AnalysisRun,
    Diagram,
    DraftComment,
    DraftState,
    Explanation,
    Finding,
    FindingState,
    Job,
    JobStatus,
    PrGroup,
    PullRequest,
    Severity,
    Verdict,
)
from assay.db.types import utcnow
from assay.git.diff_parse import DiffFile
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.analysis import queue_analysis
from assay.pipeline.common import latest_run, review_snapshot
from assay.pipeline.feature_context import (
    BATCH,
    NOTE_MAX_CHARS,
    done_run,
    feature_label,
    group_for,
    is_dependency_path,
    kind_of,
    linked_basis,
    members_of,
)
from assay.pipeline.specialists import CONTRACT_SLUG
from assay.review.prompts import BATCH_OVERVIEW, FEATURE_OVERVIEW
from assay.review.schema import (
    BATCH_OVERVIEW_SCHEMA,
    EDGE_KINDS,
    FEATURE_OVERVIEW_SCHEMA,
    BatchOverviewOutput,
    FeatureLink,
    FeatureOverviewOutput,
    FeatureRisk,
)
from assay.review.strictness import strictness
from assay.review.untrusted import visible_text
from assay.services import Services
from assay.web.views import (
    active_jobs,
    diagram_view,
    draft_view,
    finding_view,
    pr_summary,
    queue_positions,
)

log = logging.getLogger(__name__)

OVERVIEW_JOB: Final = "feature-overview"
_VERDICT_RANK: Final = {Verdict.NEEDS_CHANGES: 0, Verdict.CAREFUL_LOOK: 1, Verdict.SAFE: 2}
_FINDINGS_PER_PR: Final = 12
_FILES_PER_PR: Final = 40
_DEPENDENCY_DIFF_CHARS: Final = 6_000
_NODE_DESCRIPTION_CHARS: Final = 200
_LINKS_MAX: Final = 30
# Findings that leave a PR out of the set aside, as the PR page counts them (lib/format.ts inView).
_SET_ASIDE: Final = (
    FindingState.DISMISSED,
    FindingState.REJECTED,
    FindingState.FIXED,
    FindingState.SUPPRESSED,
    FindingState.FOLDED,
)
# The kinds you can choose for a change set, and the relation each one is stored as.
KINDS: Final = {"feature": "cross-service", BATCH: BATCH}


def _active(session: Session, pr_id: int) -> bool:
    return (
        session.scalar(
            select(AnalysisRun.id)
            .where(AnalysisRun.pr_id == pr_id, AnalysisRun.status.in_(ACTIVE_RUN_STATUSES))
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
    if not basis:
        return False
    # Runs from before batches were added carry no kind: they were checked as a feature.
    checked_as = run.config.get("linked_kind", "feature")
    kind = kind_of(group_for(session, pr.id))
    return run.config.get("linked_basis") != basis or checked_as != kind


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


def _overview_current(group: PrGroup, basis: list[int]) -> bool:
    stored = group.overview or {}
    return stored.get("basis") == basis and stored.get("kind", "feature") == kind_of(group)


def set_kind(session: Session, services: Services, group: PrGroup, kind: str) -> None:
    """Make the change set a feature or a batch. The contract checks and the overview were
    made for the other kind, so coordinate queues cross-checks, then a new overview."""
    if kind_of(group) == kind:
        return
    group.relation = KINDS[kind]
    session.flush()
    coordinate(session, services, group)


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
        and not _overview_current(group, basis)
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


def _dependency_diffs(files: list[dict[str, Any]]) -> list[str]:
    """A batch's overview sees the dependency files' diffs: they hold the versions."""
    shown: list[str] = []
    used = 0
    for diff_file in (DiffFile.from_json(f) for f in files):
        if not is_dependency_path(diff_file.path) or skip_reason(diff_file) is not None:
            continue
        rendered = render_file_diff(diff_file)
        if used + len(rendered) > _DEPENDENCY_DIFF_CHARS:
            continue
        used += len(rendered)
        shown.append(rendered)
    return shown


def _diagram_nodes(session: Session, run: AnalysisRun | None) -> list[dict[str, Any]]:
    """The parts of a run's diagram, as the overview sees them: enough to link them up."""
    diagram = (
        session.scalar(select(Diagram).where(Diagram.run_id == run.id)) if run is not None else None
    )
    if diagram is None or not diagram.applicable or not diagram.graph:
        return []
    return [
        {
            "id": str(node.get("id", "")),
            "kind": node.get("kind"),
            "label": node.get("label"),
            "status": node.get("status"),
            "description": str(node.get("description", ""))[:_NODE_DESCRIPTION_CHARS],
        }
        for node in diagram.graph.get("nodes", [])
    ]


def _member_material(session: Session, pr: PullRequest, *, batch: bool) -> dict[str, Any]:
    run = done_run(session, pr.id)
    item: dict[str, Any] = {
        "pr": _label(pr),
        "repository": pr.repo.full_name,
        "title": visible_text(pr.title),
        "branches": f"{pr.head_ref} -> {pr.base_ref}",
        "description": visible_text(pr.body)[:3000],
    }
    if run is None:
        return {**item, "analysed": False}
    explanation = session.scalar(select(Explanation).where(Explanation.run_id == run.id))
    snapshot = review_snapshot(session, pr.id)
    open_findings = [f for f in run.findings if f.state is FindingState.OPEN]
    files = list(snapshot.files) if snapshot is not None else []
    if batch:
        item["dependency_diffs"] = _dependency_diffs(files)
    else:
        item["diagram"] = _diagram_nodes(session, run)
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


def _notes(items: list[FeatureRisk], labels: set[str]) -> list[dict[str, Any]]:
    return [
        {"text": r.text, "prs": [p for p in r.prs if p in labels]} for r in items if r.text.strip()
    ]


def _links(items: list[FeatureLink], nodes: dict[str, set[str]]) -> list[dict[str, Any]]:
    """Links between the PRs' diagrams that join parts that exist, in two different PRs."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for item in items:
        key = (item.from_pr, item.from_node, item.to_pr, item.to_node)
        if (
            item.from_pr == item.to_pr
            or item.from_node not in nodes.get(item.from_pr, set())
            or item.to_node not in nodes.get(item.to_pr, set())
            or item.kind not in EDGE_KINDS
            or key in seen
        ):
            continue
        seen.add(key)
        out.append(item.model_dump() | {"what": item.what.strip()})
    return out[:_LINKS_MAX]


def _overview_fields(
    data: dict[str, Any], labels: set[str], *, batch: bool, nodes: dict[str, set[str]]
) -> dict[str, Any]:
    """The model's overview, kept to the PRs it was given and the parts of their diagrams."""
    if batch:
        out = BatchOverviewOutput.model_validate(data)
        return {
            "summary": out.summary.strip(),
            "changes": [c.model_dump() for c in out.changes if c.pr in labels and c.what.strip()],
            "outliers": _notes(out.outliers, labels),
            "risks": _notes(out.risks, labels),
        }
    output = FeatureOverviewOutput.model_validate(data)
    return {
        "summary": output.summary.strip(),
        "order": [s.model_dump() for s in output.order if s.pr in labels],
        "flow": [s.model_dump() for s in output.flow if s.what.strip()],
        "risks": _notes(output.risks, labels),
        "links": _links(output.links, nodes),
    }


def write_overview(services: Services, group_id: int) -> None:
    """One call that writes the feature overview; a failure is kept as the overview's error."""
    with services.sessions() as session:
        group = session.get(PrGroup, group_id)
        if group is None:
            return
        members = members_of(session, group)
        basis = overview_basis(session, members)
        kind = kind_of(group)
        items = [_member_material(session, pr, batch=kind == BATCH) for pr in members]
        material = {
            kind: feature_label(group, members),
            "relation": group.relation,
            "pull_requests": items,
        }
    request = LlmRequest(
        purpose="feature-overview",
        model=services.model("specialist"),
        system=[SystemBlock(BATCH_OVERVIEW if kind == BATCH else FEATURE_OVERVIEW)],
        user=json.dumps(material, indent=1),
        schema=BATCH_OVERVIEW_SCHEMA if kind == BATCH else FEATURE_OVERVIEW_SCHEMA,
        max_tokens=12000,
        effort="medium",
        run_id=None,
    )
    overview: dict[str, Any] = {"basis": basis, "kind": kind, "written_at": utcnow().isoformat()}
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        overview["error"] = str(exc)
    else:
        if result.refused or result.data is None:
            overview["error"] = "the model declined to write the overview"
        else:
            labels = {str(m["pr"]) for m in items}
            nodes = {str(m["pr"]): {n["id"] for n in m.get("diagram", [])} for m in items}
            overview |= _overview_fields(result.data, labels, batch=kind == BATCH, nodes=nodes)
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
    current = _overview_current(group, overview_basis(session, members))
    return {
        "kind": str(stored.get("kind") or "feature"),
        "summary": str(stored.get("summary") or ""),
        "order": list(stored.get("order") or []),
        "flow": list(stored.get("flow") or []),
        "changes": list(stored.get("changes") or []),
        "outliers": list(stored.get("outliers") or []),
        "risks": list(stored.get("risks") or []),
        "links": list(stored.get("links") or []),
        "error": stored.get("error"),
        "written_at": stored.get("written_at"),
        # Written from runs that are no longer each PR's latest, or for the other kind.
        "stale": bool(stored) and not current,
        "writing": _overview_queued(session, group.id),
    }


def _in_pr_findings(session: Session, pr: PullRequest) -> list[dict[str, Any]]:
    """The PR's findings as its own page shows them by default: not set aside, not below the
    repository's strictness. Findings about another PR are listed apart (cross findings)."""
    run = done_run(session, pr.id)
    if run is None:
        return []
    level = strictness(repo_strictness(session, pr.repo))
    views = [
        {**finding_view(f, level), "pr_id": pr.id, "pr_label": _label(pr)}
        for f in run.findings
        if f.related is None and f.state not in _SET_ASIDE
    ]
    return [v for v in views if not v["below_strictness"]]


def _overlaps(anchors: list[dict[str, Any]], path: object, start: object, end: object) -> bool:
    if not path or not isinstance(start, int):
        return False
    last = end if isinstance(end, int) else start
    return any(
        a.get("path") == path and a.get("start_line", 0) <= last and start <= a.get("end_line", 0)
        for a in anchors
    )


def _node_at(
    diagram: dict[str, Any] | None, path: object, start: object, end: object
) -> str | None:
    """The first part of a diagram whose lines hold a location."""
    for node in (diagram or {}).get("nodes", []):
        if _overlaps(node.get("anchors", []), path, start, end):
            return str(node["id"])
    return None


def feature_diagram(
    session: Session, members: list[PullRequest], links: list[dict[str, Any]]
) -> dict[str, Any]:
    """Every PR's diagram as one lane each, joined by the overview's links between them and by
    the findings about how one PR fits another, where both ends fall on a part of a diagram."""
    labels = {_label(pr): pr.id for pr in members}
    lanes: list[dict[str, Any]] = []
    diagrams: dict[int, dict[str, Any] | None] = {}
    for pr in members:
        run = done_run(session, pr.id)
        view = diagram_view(session, run, list(run.findings) if run is not None else [])
        usable = view if view is not None and view["applicable"] and view["nodes"] else None
        diagrams[pr.id] = usable
        lanes.append(
            {"pr_id": pr.id, "label": _label(pr), "repo": pr.repo.full_name, "diagram": usable}
        )

    def ids(pr_id: int) -> set[str]:
        return {str(n["id"]) for n in (diagrams.get(pr_id) or {}).get("nodes", [])}

    joined: list[dict[str, Any]] = []
    for link in links:
        from_id, to_id = labels.get(str(link.get("from_pr"))), labels.get(str(link.get("to_pr")))
        # Links written from older runs can name parts the current diagrams no longer have.
        if from_id is None or to_id is None:
            continue
        if link.get("from_node") not in ids(from_id) or link.get("to_node") not in ids(to_id):
            continue
        joined.append(
            {
                "from_pr_id": from_id,
                "from_node": link["from_node"],
                "to_pr_id": to_id,
                "to_node": link["to_node"],
                "kind": link.get("kind", "calls"),
                "what": link.get("what", ""),
                "finding": None,
            }
        )
    drawn: set[frozenset[tuple[int, str | None]]] = set()
    for pr in members:
        for finding in _contract_findings(session, pr):
            related = finding.related or {}
            other = related.get("pr_id")
            if not isinstance(other, int) or other not in diagrams:
                continue
            here = _node_at(diagrams[pr.id], finding.path, finding.start_line, finding.end_line)
            there = _node_at(
                diagrams[other],
                related.get("path"),
                related.get("start_line"),
                related.get("end_line"),
            )
            # Each side's contract check can raise the same mismatch: one line between them.
            pair = frozenset({(pr.id, here), (other, there)})
            if here is None or there is None or pair in drawn:
                continue
            drawn.add(pair)
            joined.append(
                {
                    "from_pr_id": pr.id,
                    "from_node": here,
                    "to_pr_id": other,
                    "to_node": there,
                    "kind": "mismatch",
                    "what": finding.title,
                    "finding": {
                        "id": finding.id,
                        "severity": finding.severity.value,
                        "title": finding.title,
                    },
                }
            )
    return {"lanes": lanes, "links": joined}


def feature_detail(session: Session, group: PrGroup) -> dict[str, Any]:
    jobs = active_jobs(session)
    positions = queue_positions(session)
    members = members_of(session, group)
    views: list[dict[str, Any]] = []
    cross: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    for pr in members:
        findings.extend(_in_pr_findings(session, pr))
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
    overview = overview_view(session, group, members)
    return {
        "id": group.id,
        "name": group.name,
        "label": feature_label(group, members),
        "note": group.note,
        "kind": kind_of(group),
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
        # Worst first; the sort is stable, so PRs keep their order within a severity.
        "findings": sorted(findings, key=lambda f: -Severity(f["severity"]).rank),
        "overview": overview,
        # A batch is the same change in each repository: there is no flow between them.
        "diagram": None
        if kind_of(group) == BATCH
        else feature_diagram(session, members, list(overview["links"])),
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
                "kind": kind_of(group),
                "member_count": len(members),
            }
        )
    return out
