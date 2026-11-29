"""Generate review (feature 8): findings become draft comments through one writer call.

Re-generating replaces drafts the user has not touched, and keeps edited or selected ones.

Findings you shortlisted while reading them always get a draft, written already included, even
where the repository's strictness would leave them out; with only_shortlisted, they are the only
ones written.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.app_settings import repo_strictness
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
    PullRequest,
    RunStatus,
    Severity,
    Side,
)
from assay.git.diff_parse import DiffSide
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.common import (
    LineReader,
    PipelineError,
    SnapshotView,
    context_pack_for,
    load_snapshot_view,
    local_mirror,
)
from assay.review.anchor import check_anchor
from assay.review.prompts import SHARED_PREAMBLE, WRITER, WRITER_TASK_INTRO
from assay.review.schema import WRITER_SCHEMA, ExtraRemark, WriterComment, WriterOutput, parse_items
from assay.review.strictness import strictness, writer_note
from assay.services import Services

GENERATE_JOB = "generate_review"
MAX_EXTRA_REMARKS = 5


@dataclass(frozen=True)
class FindingInput:
    id: int
    category: str
    severity: Severity
    confidence: ConfidenceTier
    title: str
    why_it_matters: str
    detail: str
    path: str | None
    side: Side | None
    start_line: int | None
    end_line: int | None
    in_diff: bool
    anchored: bool
    suggested_code: str | None
    shortlisted: bool = False


def latest_done_run(session: Session, pr_id: int) -> AnalysisRun | None:
    return session.scalar(
        select(AnalysisRun)
        .where(AnalysisRun.pr_id == pr_id, AnalysisRun.status == RunStatus.DONE)
        .order_by(AnalysisRun.id.desc())
        .limit(1)
    )


def suggestion_allowed(
    code: str | None, *, side: Side | None, in_diff: bool, current: list[str] | None
) -> str | None:
    """A suggestion must replace exactly the anchored RIGHT-side lines, and change something."""
    if code is None or side is not Side.RIGHT or not in_diff or current is None:
        return None
    cleaned = code.removesuffix("\n")
    if cleaned.strip() == "\n".join(current).strip():
        return None
    return cleaned


def generate_drafts(services: Services, run_id: int, *, only_shortlisted: bool = False) -> None:
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is None or run.status is not RunStatus.DONE or run.snapshot_id is None:
            raise PipelineError("review generation needs a finished analysis")
        view = load_snapshot_view(session, run.snapshot_id)
        pr_row = session.get(PullRequest, view.pr_id)
        level = strictness(repo_strictness(session, pr_row.repo) if pr_row else None)
        kept = session.scalars(
            select(DraftComment).where(
                DraftComment.pr_id == view.pr_id,
                DraftComment.snapshot_id == view.snapshot_id,
                DraftComment.origin != DraftOrigin.MANUAL,
            )
        ).all()
        # Judged by fingerprint, not finding id: re-analysing the same head creates new
        # finding rows for the same problems, and those must not get a second draft.
        # An outdated draft no longer covers its finding: a still-open one gets a new draft.
        kept_ids = [
            d.source_finding_id
            for d in kept
            if d.source_finding_id is not None
            and not _replaceable(d)
            and d.state is not DraftState.OUTDATED
        ]
        covered = set(session.scalars(select(Finding.fingerprint).where(Finding.id.in_(kept_ids))))
        inputs = [
            _finding_input(f)
            for f in run.findings
            if f.state in (FindingState.OPEN, FindingState.CONVERTED)
            and f.fingerprint not in covered
            # Your pick wins over the strictness, which only decides for the rest.
            and (
                f.shortlisted
                or (not only_shortlisted and level.drafts(f.severity, f.confidence_tier))
            )
        ]
    if only_shortlisted and not inputs:
        return

    pack = context_pack_for(services, view)
    payload = [
        {
            "finding_id": f.id,
            "category": f.category,
            "severity": f.severity.value,
            "confidence": f.confidence.value,
            "title": f.title,
            "why_it_matters": f.why_it_matters,
            "detail": f.detail,
            "path": f.path,
            "side": f.side.value if f.side else None,
            "start_line": f.start_line,
            "end_line": f.end_line,
            "suggested_fix": f.suggested_code,
        }
        for f in inputs
    ]
    request = LlmRequest(
        purpose="write_review",
        model=services.model("specialist", view.repo_id),
        system=[SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True), SystemBlock(WRITER)],
        user="\n".join(
            part
            for part in (writer_note(level), WRITER_TASK_INTRO, json.dumps(payload, indent=1))
            if part
        ),
        schema=WRITER_SCHEMA,
        max_tokens=32000,
        effort="medium",
        run_id=run_id,
    )
    result = services.llm.complete_json(request)
    if result.refused or result.data is None:
        raise LlmError("the model declined to write the review")
    output = WriterOutput.model_validate(result.data)
    comments, _ = parse_items(WriterComment, output.comments)
    remarks, _ = parse_items(ExtraRemark, output.extra_remarks)

    read_lines = LineReader(local_mirror(services, view), view)
    by_id = {f.id: f for f in inputs}
    with session_scope(services.sessions) as session:
        for draft in session.scalars(
            select(DraftComment).where(
                DraftComment.pr_id == view.pr_id,
                DraftComment.snapshot_id == view.snapshot_id,
                DraftComment.origin != DraftOrigin.MANUAL,
            )
        ):
            # Writing the shortlist alone leaves the other findings' drafts as they are.
            if _replaceable(draft) and (not only_shortlisted or draft.source_finding_id in by_id):
                session.delete(draft)
        written: set[int] = set()
        for comment in comments:
            finding = by_id.get(comment.finding_id)
            if finding is None or finding.id in written:
                continue
            written.add(finding.id)
            # An unanchored finding's lines are a guess: keep the file, drop the lines, so the
            # comment goes into the review body instead of onto a line it may not be about.
            start = finding.start_line if finding.anchored else None
            end = finding.end_line if finding.anchored else None
            current = _current_lines(
                read_lines, finding.side, finding.path, finding.start_line, finding.end_line
            )
            session.add(
                DraftComment(
                    pr_id=view.pr_id,
                    snapshot_id=view.snapshot_id,
                    source_finding_id=finding.id,
                    origin=DraftOrigin.FINDING,
                    path=finding.path,
                    side=finding.side,
                    start_line=start,
                    end_line=end,
                    generated_body=comment.body,
                    current_body=comment.body,
                    suggestion_code=suggestion_allowed(
                        comment.suggestion_code,
                        side=finding.side,
                        in_diff=finding.in_diff,
                        current=current,
                    ),
                    severity=finding.severity,
                    category=finding.category,
                    state=DraftState.SELECTED if finding.shortlisted else DraftState.DRAFT,
                )
            )
            db_finding = session.get(Finding, finding.id)
            if db_finding is not None and db_finding.state is FindingState.OPEN:
                db_finding.state = FindingState.CONVERTED
        # Extra remarks have no confidence of their own; they are anchored, like likely findings.
        allowed = [
            r
            for r in remarks
            if not only_shortlisted and level.drafts(Severity(r.severity), ConfidenceTier.LIKELY)
        ]
        for remark in allowed[:MAX_EXTRA_REMARKS]:
            _add_remark(session, view, remark, read_lines)
        pr = session.get(PullRequest, view.pr_id)
        if pr is not None and output.summary and not pr.review_body.strip():
            pr.review_body = output.summary
    services.events.bump()


def _replaceable(draft: DraftComment) -> bool:
    return draft.state is DraftState.DRAFT and draft.current_body == draft.generated_body


def _finding_input(finding: Finding) -> FindingInput:
    fix = finding.suggested_fix or {}
    code = fix.get("code")
    return FindingInput(
        id=finding.id,
        category=finding.category,
        severity=finding.severity,
        confidence=finding.confidence_tier,
        title=finding.title,
        why_it_matters=finding.why_it_matters,
        detail=finding.detail,
        path=finding.path,
        side=finding.side,
        start_line=finding.start_line,
        end_line=finding.end_line,
        in_diff=finding.in_diff,
        anchored=finding.anchor_status is not AnchorStatus.UNANCHORED,
        suggested_code=code if isinstance(code, str) else None,
        shortlisted=finding.shortlisted,
    )


def _current_lines(
    read_lines: LineReader, side: Side | None, path: str | None, start: int | None, end: int | None
) -> list[str] | None:
    if side is None or path is None or start is None or end is None:
        return None
    lines = read_lines(DiffSide(side.value), path)
    if lines is None or end > len(lines):
        return None
    return lines[start - 1 : end]


def _add_remark(
    session: Session, view: SnapshotView, remark: ExtraRemark, read_lines: LineReader
) -> None:
    side = DiffSide(remark.side)
    anchor = check_anchor(
        path=remark.path,
        side=side,
        start_line=remark.start_line,
        end_line=remark.end_line,
        quote=remark.quote,
        diff_files=view.files_by_path,
        read_lines=read_lines,
    )
    if not anchor.anchored or not anchor.in_diff:
        return  # extra remarks must point at real, commentable code
    db_side = Side(side.value)
    current = _current_lines(read_lines, db_side, remark.path, anchor.start_line, anchor.end_line)
    session.add(
        DraftComment(
            pr_id=view.pr_id,
            snapshot_id=view.snapshot_id,
            origin=DraftOrigin.REVIEW_GENERATION,
            path=remark.path,
            side=db_side,
            start_line=anchor.start_line,
            end_line=anchor.end_line,
            generated_body=remark.body,
            current_body=remark.body,
            suggestion_code=suggestion_allowed(
                remark.suggestion_code, side=db_side, in_diff=True, current=current
            ),
            severity=Severity(remark.severity),
            category=remark.category,
        )
    )
