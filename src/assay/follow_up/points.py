"""Your own points, checked against a finished analysis (Follow-up, step 3).

You type what else you want looked at ("is the empty list handled?", "every endpoint needs a
permission check"), one point per line. One tool-using call checks every point against the
code. A point that holds becomes a finding of that analysis, raised by you (source
"your-points"), with a draft comment selected for your next post; the verdict and risk are
worked out again. Points that do not hold come back with the reason. Nothing else is reviewed
again.

Your findings stay with the PR after new commits: tracking (pipeline.tracking) carries them
forward like any other, without asking the model again when their file did not change.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.analysis.risk import risk_score
from assay.chat.tools import ChatTools
from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    AnchorStatus,
    ConfidenceTier,
    DraftComment,
    DraftOrigin,
    DraftState,
    Finding,
    FindingState,
    Job,
    PrSnapshot,
    PullRequest,
    ReviewPoints,
    RunStatus,
)
from assay.db.types import utcnow
from assay.follow_up.asking import Question, ask_with_tools
from assay.follow_up.sources import POINTS_AGENT
from assay.git.mirror import Mirror
from assay.llm.gateway import SystemBlock
from assay.pipeline.analysis import VERDICT_LABELS, agent_facts, anchor_raw, build_finding
from assay.pipeline.common import (
    LineReader,
    PipelineError,
    SnapshotView,
    context_pack_for,
    load_snapshot_view,
    local_mirror,
)
from assay.pipeline.drafts import latest_done_run, suggestion_allowed
from assay.review.prompts import POINTS, POINTS_TASK_INTRO, SHARED_PREAMBLE
from assay.review.schema import POINTS_SCHEMA, PointResult, PointsOutput, RawFindingModel
from assay.review.verdict import FindingFacts, compute_verdict, risk_severities
from assay.services import Services

POINTS_JOB: Final = "check_points"
MAX_POINTS: Final = 12
MAX_TEXT: Final = 4000
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
_LIVE = (FindingState.OPEN, FindingState.CONVERTED)


class PointsError(Exception):
    pass


def split_points(text: str) -> list[str]:
    """One point per non-empty line, without list markers."""
    points = [_BULLET.sub("", line).strip() for line in text.splitlines()]
    return [p for p in points if p][:MAX_POINTS]


def queue_points(session: Session, pr_id: int, text: str) -> ReviewPoints:
    """Queue a check of your points against the PR's latest finished analysis."""
    points = split_points(text[:MAX_TEXT])
    if not points:
        raise PointsError("Type at least one point to check.")
    run = latest_done_run(session, pr_id)
    if run is None or run.snapshot_id is None:
        raise PointsError("Analyse the PR first; your points are checked against an analysis.")
    busy = session.scalar(
        select(ReviewPoints.id).where(
            ReviewPoints.pr_id == pr_id, ReviewPoints.status.in_(["queued", "running"])
        )
    )
    if busy is not None:
        raise PointsError("Your last points are still being checked.")
    row = ReviewPoints(pr_id=pr_id, run_id=run.id, text="\n".join(points))
    session.add(row)
    session.flush()
    session.add(Job(type=POINTS_JOB, payload={"points_id": row.id}))
    return row


def check_points(services: Services, points_id: int) -> None:
    with session_scope(services.sessions) as session:
        row = session.get(ReviewPoints, points_id)
        if row is None or row.status == "done":
            return
        run = session.get(AnalysisRun, row.run_id) if row.run_id else None
        if run is None or run.snapshot_id is None or run.status is not RunStatus.DONE:
            row.status, row.error, row.finished_at = "failed", "the analysis is gone", utcnow()
            return
        row.status, row.error = "running", None
        view = load_snapshot_view(session, run.snapshot_id)
        points = row.text.splitlines()
        run_id = run.id
    services.events.bump()

    try:
        mirror = local_mirror(services, view)
        results, cost = _ask(services, view, mirror, points)
        target = _Target(view, run_id, points_id, LineReader(mirror, view))
        with session_scope(services.sessions) as session:
            row = session.get(ReviewPoints, points_id)
            run = session.get(AnalysisRun, run_id)
            if row is None or run is None:  # pragma: no cover - deleted meanwhile
                return
            row.results = [
                _store(session, target, number, points[number - 1], result)
                for number, result in results
            ]
            recount(session, run)
            row.status, row.finished_at, row.cost_usd = "done", utcnow(), cost
    except (PointsError, PipelineError, OSError) as exc:
        with session_scope(services.sessions) as session:
            failed = session.get(ReviewPoints, points_id)
            if failed is not None:
                failed.status, failed.error, failed.finished_at = "failed", str(exc), utcnow()
    finally:
        services.events.bump()


def _ask(
    services: Services, view: SnapshotView, mirror: Mirror, points: list[str]
) -> tuple[list[tuple[int, PointResult]], float]:
    """The model's answer for every point, and what it cost."""
    pack = context_pack_for(services, view)
    tools = ChatTools(mirror, view.head_sha, view.merge_base_sha)
    numbered = "\n".join(f"{n}. {p}" for n, p in enumerate(points, start=1))
    answer = ask_with_tools(
        services,
        Question(
            purpose="points",
            model=services.model("verifier", view.repo_id),
            system=[
                SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True),
                SystemBlock(POINTS),
            ],
            brief=f"{POINTS_TASK_INTRO}\n{numbered}",
            schema=POINTS_SCHEMA,
            effort=services.settings.verify_effort,
        ),
        tools.run,
    )
    results = _parse(answer.data, len(points)) if answer.data else None
    if results is None:
        raise PointsError(answer.error or "the answer did not match the schema")
    return results, answer.cost_usd


def _parse(data: dict[str, Any], count: int) -> list[tuple[int, PointResult]] | None:
    """One result per point, in order; a point the answer left out is unclear."""
    try:
        output = PointsOutput.model_validate(data)
    except ValidationError:
        return None
    found: dict[int, PointResult] = {}
    for item in output.points:
        try:
            result = PointResult.model_validate(item)
        except ValidationError:
            continue
        if 1 <= result.point <= count and result.point not in found:
            found[result.point] = result
    missing = PointResult(point=0, verdict="unclear", reason="the model did not answer this point")
    return [(n, found.get(n, missing)) for n in range(1, count + 1)]


@dataclass(frozen=True)
class _Target:
    """Where a point's finding goes: the analysis checked, at its snapshot."""

    view: SnapshotView
    run_id: int
    points_id: int
    read_lines: LineReader


def _store(
    session: Session, target: _Target, number: int, text: str, result: PointResult
) -> dict[str, Any]:
    """The point's result as stored; a point that holds also becomes a finding and a draft."""
    stored: dict[str, Any] = {
        "point": number,
        "text": text,
        "verdict": result.verdict,
        "reason": result.reason.strip(),
        "finding_id": None,
    }
    if result.verdict != "holds" or result.finding is None:
        return stored
    try:
        raw = RawFindingModel.model_validate(result.finding)
    except ValidationError:
        stored["reason"] += " (the location it gave could not be used)"
        return stored
    view = target.view
    anchor = anchor_raw(view, raw, target.read_lines)
    source = {"agent": POINTS_AGENT, "points_id": target.points_id}
    finding = build_finding(view, raw, anchor, source)
    finding.run_id, finding.pr_id = target.run_id, view.pr_id
    anchored = anchor.status is not AnchorStatus.UNANCHORED
    finding.confidence_tier = ConfidenceTier.CONFIRMED if anchored else ConfidenceTier.LIKELY
    finding.confidence_basis = f"you raised it; checked against the code: {stored['reason']}"
    finding.verification = {"status": "yours", "notes": stored["reason"]}
    finding.shortlisted = True
    session.add(finding)
    session.flush()
    stored["finding_id"] = finding.id
    comment = str(result.finding.get("comment") or "").strip() or raw.title
    lines: list[str] | None = None
    if anchored and anchor.start_line is not None and anchor.end_line is not None:
        current = target.read_lines(anchor.side, anchor.path)
        lines = current[anchor.start_line - 1 : anchor.end_line] if current is not None else None
    session.add(
        DraftComment(
            pr_id=view.pr_id,
            snapshot_id=view.snapshot_id,
            source_finding_id=finding.id,
            origin=DraftOrigin.FINDING,
            path=finding.path,
            side=finding.side,
            start_line=finding.start_line if anchored else None,
            end_line=finding.end_line if anchored else None,
            generated_body=comment,
            current_body=comment,
            suggestion_code=suggestion_allowed(
                (finding.suggested_fix or {}).get("code"),
                side=finding.side,
                in_diff=finding.in_diff,
                current=lines,
            ),
            severity=finding.severity,
            category=finding.category,
            state=DraftState.SELECTED,
        )
    )
    return stored


def recount(session: Session, run: AnalysisRun) -> None:
    """The run's verdict, and the PR's counts and risk, after findings were added to it."""
    session.flush()
    findings = list(session.scalars(select(Finding).where(Finding.run_id == run.id)))
    # Drafting a finding marks it converted; it is still a live problem, so it counts here as
    # it did when the analysis first worked out the verdict and the risk.
    live = [f for f in findings if f.state in _LIVE]
    facts = [
        FindingFacts(f.category, f.severity, f.confidence_tier, FindingState.OPEN, f.title)
        for f in live
    ]
    verdict, reasons = compute_verdict(facts, [agent_facts(a) for a in run.agent_runs])
    if verdict is not run.verdict:
        run.verdict = verdict
        run.verdict_reason = f"{VERDICT_LABELS[verdict]}: {'; '.join(reasons[:3])}."
    pr = session.get(PullRequest, run.pr_id)
    if pr is None:  # pragma: no cover - foreign key
        return
    pr.verdict = verdict
    open_severities = risk_severities(findings)
    pr.severity_counts = dict(Counter(open_severities))
    snapshot = session.get(PrSnapshot, run.snapshot_id) if run.snapshot_id else None
    pr.risk_score = risk_score(snapshot.signals if snapshot else {}, open_severities)


def points_view(row: ReviewPoints) -> dict[str, Any]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "text": row.text,
        "status": row.status,
        "results": list(row.results),
        "error": row.error,
        "cost_usd": row.cost_usd,
        "created_at": row.created_at.isoformat(),
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def recent_points(session: Session, pr_id: int, limit: int = 10) -> list[ReviewPoints]:
    return list(
        session.scalars(
            select(ReviewPoints)
            .where(ReviewPoints.pr_id == pr_id)
            .order_by(ReviewPoints.id.desc())
            .limit(limit)
        )
    )
