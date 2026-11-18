"""The assessment run: ingest, review, anchor, verdict.

Every stage writes its result before the next starts, and the run records the last finished
stage, so a run interrupted by a crash resumes instead of restarting.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from prwb.analysis.context_pack import OVER_BUDGET
from prwb.analysis.risk import risk_score
from prwb.analysis.secret_scan import mask_secrets
from prwb.analysis.signals import compute_signals
from prwb.db.engine import session_scope
from prwb.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    AnchorStatus,
    ConfidenceTier,
    Explanation,
    Finding,
    FindingState,
    Job,
    LlmCall,
    MyStatus,
    PrSnapshot,
    PrThread,
    PullRequest,
    RawFinding,
    Repo,
    RunStatus,
    Severity,
    Side,
    Verdict,
)
from prwb.db.types import utcnow
from prwb.git.diff_parse import DiffSide, LineKind
from prwb.github.reader import GitHubReader, PullInfo
from prwb.github.urls import PrRef
from prwb.llm.gateway import LlmError, LlmRequest, SystemBlock
from prwb.pipeline.common import (
    LineReader,
    PipelineError,
    SnapshotView,
    context_pack_for,
    load_snapshot_view,
    local_mirror,
    mirror_seed,
)
from prwb.review.anchor import check_anchor, fingerprint
from prwb.review.categories import CATEGORY_SLUGS
from prwb.review.prompts import (
    EXPLAIN_TASK,
    EXPLAINER,
    GENERAL_REVIEWER,
    REVIEW_TASK,
    SHARED_PREAMBLE,
    VERDICT_REASON,
)
from prwb.review.schema import (
    EXPLANATION_SCHEMA,
    REVIEW_SCHEMA,
    VERDICT_REASON_SCHEMA,
    ExplanationOutput,
    RawFindingModel,
    ReviewOutput,
    parse_items,
)
from prwb.review.verdict import AgentFacts, FindingFacts, compute_verdict
from prwb.services import Services

GENERAL_AGENT = "general"
SECRET_AGENT = "secret-scan"  # noqa: S105 - an agent name, not a credential
AGENT_VERSION = 1
STAGES = ("ingest", "review", "explain", "anchor", "verdict")
ANALYSE_JOB = "analyse"


# --- queueing -------------------------------------------------------------------------------


def get_or_create_pr(session: Session, services: Services, ref: PrRef) -> PullRequest:
    owner, name = ref.owner.lower(), ref.repo.lower()
    repo = session.scalar(select(Repo).where(Repo.owner == owner, Repo.name == name))
    if repo is None:
        repo = Repo(
            owner=owner,
            name=name,
            remote_url=services.remote_url(owner, name),
            mirror_path=str(services.mirror_path(owner, name)),
        )
        session.add(repo)
        session.flush()
    pr = session.scalar(
        select(PullRequest).where(PullRequest.repo_id == repo.id, PullRequest.number == ref.number)
    )
    if pr is None:
        pr = PullRequest(repo_id=repo.id, number=ref.number, url=ref.html_url)
        session.add(pr)
        session.flush()
    return pr


def queue_analysis(session: Session, services: Services, pr: PullRequest) -> AnalysisRun:
    """Queue a run, unless one is already queued or running for this PR."""
    active = session.scalar(
        select(AnalysisRun).where(
            AnalysisRun.pr_id == pr.id,
            AnalysisRun.status.in_([RunStatus.QUEUED, RunStatus.RUNNING]),
        )
    )
    if active is not None:
        return active
    settings = services.settings
    run = AnalysisRun(
        pr_id=pr.id,
        kind="assessment",
        config={
            "agents": {GENERAL_AGENT: AGENT_VERSION},
            "models": {"review": settings.specialist_model, "small": settings.small_model},
            "effort": settings.review_effort,
        },
    )
    session.add(run)
    session.flush()
    session.add(Job(type=ANALYSE_JOB, payload={"run_id": run.id}))
    return run


# --- running --------------------------------------------------------------------------------


def run_analysis(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        if run.status is RunStatus.DONE:
            return
        run.status = RunStatus.RUNNING
        run.error = None
        done = run.stage
    services.events.bump()

    start = STAGES.index(done) + 1 if done in STAGES else 0
    try:
        for stage in STAGES[start:]:
            _STAGE_FUNCTIONS[stage](services, run_id)
            with session_scope(services.sessions) as session:
                _get_run(session, run_id).stage = stage
            services.events.bump()
    except Exception as exc:
        with session_scope(services.sessions) as session:
            run = _get_run(session, run_id)
            run.status = RunStatus.FAILED
            run.error = f"{type(exc).__name__}: {exc}"[:4000]
            run.finished_at = utcnow()
        services.events.bump()
        raise


def _get_run(session: Session, run_id: int) -> AnalysisRun:
    run = session.get(AnalysisRun, run_id)
    if run is None:
        raise PipelineError(f"analysis run {run_id} not found")
    return run


def _snapshot_id(services: Services, run_id: int) -> int:
    with session_scope(services.sessions) as session:
        snapshot_id = _get_run(session, run_id).snapshot_id
    if snapshot_id is None:
        raise PipelineError("run has no snapshot; ingest did not finish")
    return snapshot_id


# --- stage 1: ingest ------------------------------------------------------------------------


def stage_ingest(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        pr = session.get(PullRequest, run.pr_id)
        if pr is None:  # pragma: no cover - foreign key
            raise PipelineError("pull request missing")
        repo = pr.repo
        ref = PrRef(repo.owner, repo.name, pr.number)
        remote_url, seed = repo.remote_url, mirror_seed(repo)

    with services.github(ref.owner) as rest:
        reader = GitHubReader(rest)
        info = reader.pull(ref)
        mirror = services.mirror(ref.owner, ref.repo, remote_url, network=True)
        mirror.ensure(seed_from=seed)
        mirror.fetch_pull(ref.number, info.base_ref)
        if not mirror.has_commit(info.head_sha):
            # The PR moved between the API read and the fetch: read again once.
            info = reader.pull(ref)
            mirror.fetch_pull(ref.number, info.base_ref)
            if not mirror.has_commit(info.head_sha):
                raise PipelineError(f"head commit {info.head_sha[:12]} not found after fetching")
        if not mirror.has_commit(info.base_sha):
            raise PipelineError(f"base commit {info.base_sha[:12]} not found after fetching")
        merge_base = mirror.merge_base(info.base_sha, info.head_sha)
        files = mirror.diff(merge_base, info.head_sha)
        mirror.pin(info.head_sha)
        comments = reader.review_comments(ref)
        ci_status = reader.ci_status(ref, info.head_sha)

    signals = compute_signals(files, ci_status)
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        pr = session.get(PullRequest, run.pr_id)
        if pr is None:  # pragma: no cover - foreign key
            raise PipelineError("pull request missing")
        _update_pr(pr, info, ci_status)
        snapshot = session.scalar(
            select(PrSnapshot).where(
                PrSnapshot.pr_id == pr.id,
                PrSnapshot.head_sha == info.head_sha,
                PrSnapshot.merge_base_sha == merge_base,
            )
        )
        if snapshot is None:
            snapshot = PrSnapshot(pr_id=pr.id, head_sha=info.head_sha, merge_base_sha=merge_base)
            session.add(snapshot)
        snapshot.base_sha = info.base_sha
        snapshot.files = [f.to_json() for f in files]
        snapshot.signals = signals
        snapshot.stats = {
            "files": len(files),
            "additions": signals["additions"],
            "deletions": signals["deletions"],
        }
        session.flush()
        run.snapshot_id = snapshot.id

        session.execute(delete(PrThread).where(PrThread.pr_id == pr.id))
        for comment in comments:
            session.add(
                PrThread(
                    pr_id=pr.id,
                    github_id=comment.id,
                    in_reply_to_id=comment.in_reply_to_id,
                    author=comment.author,
                    path=comment.path,
                    side=Side(comment.side) if comment.side else None,
                    line=comment.line,
                    start_line=comment.start_line,
                    original_line=comment.original_line,
                    commit_id=comment.commit_id,
                    body=comment.body,
                    html_url=comment.html_url,
                    created_at_github=comment.created_at,
                )
            )


def _update_pr(pr: PullRequest, info: PullInfo, ci_status: str) -> None:
    pr.title = info.title
    pr.body = info.body
    pr.author = info.author
    pr.state = info.state
    pr.draft = info.draft
    pr.base_ref = info.base_ref
    pr.head_ref = info.head_ref
    pr.head_sha = info.head_sha
    pr.base_sha = info.base_sha
    pr.additions = info.additions
    pr.deletions = info.deletions
    pr.changed_files = info.changed_files
    pr.ci_status = ci_status
    if info.html_url:
        pr.url = info.html_url


# --- stage 4 (the general agent) ------------------------------------------------------------


def stage_review(services: Services, run_id: int) -> None:
    snapshot_id = _snapshot_id(services, run_id)
    with session_scope(services.sessions) as session:
        view = load_snapshot_view(session, snapshot_id)
    pack = context_pack_for(services, view)
    request = LlmRequest(
        purpose=f"review:{GENERAL_AGENT}",
        model=services.settings.specialist_model,
        system=[
            SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True),
            SystemBlock(GENERAL_REVIEWER),
        ],
        user=REVIEW_TASK,
        schema=REVIEW_SCHEMA,
        max_tokens=services.settings.review_max_tokens,
        effort=services.settings.review_effort,
        run_id=run_id,
    )
    status, error, output, call_id, cost = AgentRunStatus.DONE, None, None, None, 0.0
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        status, error = AgentRunStatus.FAILED, str(exc)
    else:
        call_id, cost = result.call_id, result.cost_usd
        if result.refused:
            status = AgentRunStatus.REFUSED
            error = f"the model declined ({result.refusal_category or 'no category'})"
        else:
            output = ReviewOutput.model_validate(result.data)

    skipped = [{"path": p, "reason": r} for p, r in sorted(pack.files_skipped.items())]
    if status is AgentRunStatus.DONE and not pack.complete:
        status = AgentRunStatus.PARTIAL

    with session_scope(services.sessions) as session:
        old = select(AgentRun.id).where(
            AgentRun.run_id == run_id, AgentRun.agent_slug == GENERAL_AGENT
        )
        session.execute(delete(RawFinding).where(RawFinding.agent_run_id.in_(old)))
        session.execute(
            delete(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == GENERAL_AGENT)
        )
        agent_run = AgentRun(
            run_id=run_id,
            agent_slug=GENERAL_AGENT,
            agent_version=AGENT_VERSION,
            required=True,
            status=status,
            selection_reason="Phase 1 runs one general agent on every PR",
            selected_by="rule",
            categories=list(CATEGORY_SLUGS),
            categories_checked=list(output.categories_checked) if output else None,
            files_examined=pack.files_included if output else [],
            files_skipped=skipped,
            error=error,
            cost_usd=cost,
        )
        session.add(agent_run)
        session.flush()
        if call_id is not None:
            call = session.get(LlmCall, call_id)
            if call is not None:
                call.agent_run_id = agent_run.id
        run = _get_run(session, run_id)
        run.config = {
            **run.config,
            "conventions_read": pack.conventions_read,
            "knowledge_notes": pack.notes_used,
        }
        if output is not None:
            run.summary = output.summary
            for item in output.findings:
                session.add(RawFinding(agent_run_id=agent_run.id, payload=item))


# --- explanation (feature 4) ----------------------------------------------------------------


def order_walkthrough(
    output: ExplanationOutput, included: list[str], skipped: dict[str, str]
) -> list[dict[str, Any]]:
    """Reviewed files in the model's reading order, then any it left out, then skipped files.

    Paths the model invented are dropped, so every entry is a file in the diff.
    """
    notes = {note.path: note.summary.strip() for note in output.files if note.path in included}
    ordered: list[str] = []
    for path in [*output.reading_order, *included]:
        if path in included and path not in ordered:
            ordered.append(path)
    walkthrough: list[dict[str, Any]] = [{"path": p, "summary": notes.get(p, "")} for p in ordered]
    walkthrough += [
        {"path": path, "summary": "", "skipped": reason} for path, reason in sorted(skipped.items())
    ]
    return walkthrough


def stage_explain(services: Services, run_id: int) -> None:
    """Never fails the run: without an explanation the review is still complete."""
    snapshot_id = _snapshot_id(services, run_id)
    with session_scope(services.sessions) as session:
        view = load_snapshot_view(session, snapshot_id)
    pack = context_pack_for(services, view)
    request = LlmRequest(
        purpose="explain",
        model=services.settings.specialist_model,
        system=[
            SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True),
            SystemBlock(EXPLAINER),
        ],
        user=EXPLAIN_TASK,
        schema=EXPLANATION_SCHEMA,
        max_tokens=16000,
        effort="medium",
        run_id=run_id,
    )
    explanation = Explanation(run_id=run_id)
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        explanation.error = str(exc)
    else:
        if result.refused or result.data is None:
            explanation.error = "the model declined to explain this PR"
        else:
            output = ExplanationOutput.model_validate(result.data)
            explanation.why = output.why.strip()
            explanation.how = output.how.strip()
            explanation.walkthrough = order_walkthrough(
                output, pack.files_included, pack.files_skipped
            )
    with session_scope(services.sessions) as session:
        session.execute(delete(Explanation).where(Explanation.run_id == run_id))
        session.add(explanation)


# --- stage 6: anchor check ------------------------------------------------------------------


def stage_anchor(services: Services, run_id: int) -> None:
    snapshot_id = _snapshot_id(services, run_id)
    with session_scope(services.sessions) as session:
        view = load_snapshot_view(session, snapshot_id)
        snapshot = session.get(PrSnapshot, snapshot_id)
        committed = list(snapshot.signals.get("committed_secrets", [])) if snapshot else []
        raws = list(
            session.scalars(
                select(RawFinding.payload)
                .join(AgentRun, RawFinding.agent_run_id == AgentRun.id)
                .where(AgentRun.run_id == run_id, AgentRun.agent_slug == GENERAL_AGENT)
                .order_by(RawFinding.id)
            )
        )
        dismissed = set(
            session.scalars(
                select(Finding.fingerprint).where(
                    Finding.pr_id == view.pr_id,
                    Finding.run_id != run_id,
                    Finding.state == FindingState.DISMISSED,
                )
            )
        )

    read_lines = LineReader(local_mirror(services, view), view)
    findings, dropped = _anchor_agent_findings(view, raws, read_lines)
    findings += _secret_findings(view, committed)

    with session_scope(services.sessions) as session:
        session.execute(delete(Finding).where(Finding.run_id == run_id))
        session.execute(
            delete(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == SECRET_AGENT)
        )
        session.add(
            AgentRun(
                run_id=run_id,
                agent_slug=SECRET_AGENT,
                required=False,
                status=AgentRunStatus.DONE,
                selection_reason="always runs; local pattern scan, no model",
                selected_by="rule",
                categories=["security"],
                categories_checked=["security"],
                files_examined=[f.path for f in view.files if not f.binary],
            )
        )
        if dropped:
            general = session.scalar(
                select(AgentRun).where(
                    AgentRun.run_id == run_id, AgentRun.agent_slug == GENERAL_AGENT
                )
            )
            if general is not None:
                general.error = f"{dropped} malformed finding(s) dropped"
        for finding in findings:
            finding.run_id = run_id
            finding.pr_id = view.pr_id
            if finding.fingerprint in dismissed:
                finding.state = FindingState.DISMISSED
            session.add(finding)


def _anchor_agent_findings(
    view: SnapshotView, raws: list[dict[str, Any]], read_lines: LineReader
) -> tuple[list[Finding], int]:
    models, dropped = parse_items(RawFindingModel, raws)
    files = view.files_by_path
    findings: list[Finding] = []
    for raw in models:
        side = DiffSide(raw.side)
        anchor = check_anchor(
            path=raw.path,
            side=side,
            start_line=raw.start_line,
            end_line=raw.end_line,
            quote=raw.quote,
            diff_files=files,
            read_lines=read_lines,
        )
        if anchor.status is AnchorStatus.EXACT:
            tier, basis = (
                ConfidenceTier.LIKELY,
                "quoted code found at the anchored lines; not independently verified",
            )
        elif anchor.status is AnchorStatus.RELOCATED:
            tier = ConfidenceTier.LIKELY
            basis = (
                f"quoted code found at lines {anchor.start_line}-{anchor.end_line}, not where the "
                "agent pointed; anchor moved; not independently verified"
            )
        else:
            tier, basis = (
                ConfidenceTier.SPECULATIVE,
                "quoted code not found in the file; possibly invented",
            )
        fix = None
        if raw.suggested_fix is not None and anchor.anchored and side is DiffSide.RIGHT:
            fix = {
                "start_line": anchor.start_line,
                "end_line": anchor.end_line,
                "code": raw.suggested_fix.code,
            }
        findings.append(
            Finding(
                category=raw.category,
                severity=Severity(raw.severity),
                confidence_tier=tier,
                confidence_basis=basis,
                title=raw.title[:500],
                why_it_matters=raw.why_it_matters,
                detail=raw.detail,
                path=raw.path,
                side=Side(side.value),
                start_line=anchor.start_line,
                end_line=anchor.end_line,
                head_sha=view.head_sha,
                in_diff=anchor.in_diff,
                anchor_status=anchor.status,
                evidence=[
                    {
                        "path": raw.path,
                        "start_line": anchor.start_line,
                        "end_line": anchor.end_line,
                        "quote": raw.quote,
                    }
                ],
                assumptions=raw.assumptions,
                suggested_fix=fix,
                sources=[{"agent": GENERAL_AGENT, "agent_version": AGENT_VERSION}],
                verification={"status": "not_run"},
                fingerprint=fingerprint(view.full_name, raw.path, raw.quote, raw.category),
            )
        )
    return findings, dropped


def _added_line_text(view: SnapshotView, path: str, line: int) -> str:
    diff_file = view.files_by_path.get(path)
    if diff_file is not None:
        for hunk in diff_file.hunks:
            for diff_line in hunk.lines:
                if diff_line.kind is LineKind.ADD and diff_line.new_no == line:
                    return str(diff_line.text)
    return ""


def _secret_findings(view: SnapshotView, committed: list[dict[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    for hit in committed:
        generic = bool(hit.get("generic"))
        quote = mask_secrets(_added_line_text(view, hit["path"], hit["line"]))
        kind = hit["kind"]
        findings.append(
            Finding(
                category="security",
                severity=Severity.MEDIUM if generic else Severity.CRITICAL,
                confidence_tier=ConfidenceTier.LIKELY if generic else ConfidenceTier.CONFIRMED,
                confidence_basis=(
                    "matches a generic credential pattern; check whether it is real"
                    if generic
                    else f"matches the {kind} format exactly"
                ),
                title=f"{kind} committed in {hit['path']}",
                why_it_matters=(
                    "Anyone who can read the repository can use it, and it stays in git history "
                    "after it is removed from the branch, so it must be rotated."
                ),
                detail=(
                    f"Line {hit['line']} adds what looks like a {kind}. Move it to a secret store "
                    "or environment variable, rotate the exposed value, and remove it from history "
                    "if the repository policy requires that."
                ),
                path=hit["path"],
                side=Side.RIGHT,
                start_line=hit["line"],
                end_line=hit["line"],
                head_sha=view.head_sha,
                in_diff=True,
                anchor_status=AnchorStatus.EXACT,
                evidence=[
                    {
                        "path": hit["path"],
                        "start_line": hit["line"],
                        "end_line": hit["line"],
                        "quote": quote,
                    }
                ],
                assumptions=[],
                suggested_fix=None,
                sources=[{"agent": SECRET_AGENT}],
                verification={"status": "deterministic"},
                fingerprint=fingerprint(view.full_name, hit["path"], quote, "security"),
            )
        )
    return findings


# --- stage 8: verdict -----------------------------------------------------------------------


def stage_verdict(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        finding_facts = [
            FindingFacts(f.category, f.severity, f.confidence_tier, f.state, f.title)
            for f in run.findings
        ]
        agents = [agent_facts(a) for a in run.agent_runs]

    verdict, reasons = compute_verdict(finding_facts, agents)
    reason = _verdict_sentence(services, run_id, verdict, reasons, finding_facts)

    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        run.verdict = verdict
        run.verdict_reason = reason
        run.status = RunStatus.DONE
        run.finished_at = utcnow()
        run.cost_usd = float(
            session.scalar(
                select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(
                    LlmCall.run_id == run_id
                )
            )
            or 0.0
        )
        pr = session.get(PullRequest, run.pr_id)
        if pr is None:  # pragma: no cover - foreign key
            raise PipelineError("pull request missing")
        pr.verdict = verdict
        open_severities = [f.severity.value for f in run.findings if f.state is FindingState.OPEN]
        pr.severity_counts = dict(Counter(open_severities))
        snapshot = session.get(PrSnapshot, run.snapshot_id) if run.snapshot_id else None
        pr.risk_score = risk_score(snapshot.signals if snapshot else {}, open_severities)
        if pr.my_status is MyStatus.NEW:
            pr.my_status = MyStatus.ANALYSED


def agent_facts(agent: AgentRun) -> AgentFacts:
    """Verdict inputs for an agent run. Only over-budget skips reduce coverage."""
    over_budget = {
        s["path"]: s["reason"] for s in agent.files_skipped if s.get("reason") == OVER_BUDGET
    }
    return AgentFacts(
        slug=agent.agent_slug,
        required=agent.required,
        status=agent.status,
        categories=list(agent.categories),
        categories_checked=agent.categories_checked,
        files_examined=list(agent.files_examined),
        files_skipped=over_budget,
        error=agent.error,
    )


_SEVERITY_ORDER = {s: s.rank for s in Severity}


def _verdict_sentence(
    services: Services,
    run_id: int,
    verdict: Verdict,
    reasons: list[str],
    findings: list[FindingFacts],
) -> str:
    fallback = _fallback_sentence(verdict, reasons)
    top = sorted(
        (f for f in findings if f.state is FindingState.OPEN),
        key=lambda f: -_SEVERITY_ORDER[f.severity],
    )[:8]
    payload = {
        "verdict": verdict.value,
        "decided_by": reasons[:5],
        "findings": [
            {
                "severity": f.severity.value,
                "confidence": f.confidence.value,
                "category": f.category,
                "title": f.title,
            }
            for f in top
        ],
    }
    request = LlmRequest(
        purpose="verdict_reason",
        model=services.settings.small_model,
        system=[SystemBlock(VERDICT_REASON)],
        user=json.dumps(payload, indent=1),
        schema=VERDICT_REASON_SCHEMA,
        max_tokens=2000,
        effort="low",
        run_id=run_id,
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError:
        return fallback
    if result.refused or result.data is None:
        return fallback
    sentence = str(result.data.get("reason", "")).strip()
    return sentence or fallback


def _fallback_sentence(verdict: Verdict, reasons: list[str]) -> str:
    label = {
        Verdict.NEEDS_CHANGES: "Needs changes",
        Verdict.CAREFUL_LOOK: "Needs a careful look",
        Verdict.SAFE: "Safe to approve",
    }[verdict]
    return f"{label}: {'; '.join(reasons[:3])}."


_STAGE_FUNCTIONS: dict[str, Callable[[Services, int], None]] = {
    "ingest": stage_ingest,
    "review": stage_review,
    "explain": stage_explain,
    "anchor": stage_anchor,
    "verdict": stage_verdict,
}
