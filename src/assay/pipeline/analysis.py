"""The assessment run: ingest, triage, specialist review, explain, anchor, merge, verdict.

Every stage writes its result before the next starts, and the run records the last finished
stage, so a run interrupted by a crash resumes instead of restarting. A run that meets the
plan's usage limit pauses the same way, and carries on after the reset (pipeline.pause).
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from assay.agent_registry import load_agents
from assay.analysis.call_sites import TOO_COMMON, find_call_sites
from assay.analysis.co_change import HISTORY_COMMITS, companions
from assay.analysis.context_pack import reduces_coverage
from assay.analysis.risk import risk_score
from assay.analysis.secret_scan import mask_secrets
from assay.analysis.signals import compute_signals
from assay.app_settings import review_effort, reviews_test_files, spending
from assay.db.engine import session_scope
from assay.db.models import (
    ACTIVE_RUN_STATUSES,
    LIVE_FINDING_STATES,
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
    PullRequest,
    RawFinding,
    Repo,
    RunStatus,
    Severity,
    Side,
    Verdict,
)
from assay.db.types import utcnow
from assay.git.diff_parse import DiffFile, DiffSide, LineKind
from assay.git.mirror import GrepHit, Mirror, check_sha
from assay.github.reader import GitHubReader, PullInfo
from assay.github.urls import PrRef
from assay.groups import analysed_members
from assay.llm.gateway import LimitReachedError, LlmError, LlmRequest, SharedSchema, SystemBlock
from assay.outcomes import store_threads
from assay.pipeline import draft_carry
from assay.pipeline.budget import OVER_CAP, estimate, over_cap
from assay.pipeline.common import (
    LineReader,
    PipelineError,
    SnapshotView,
    context_pack_for,
    deep_review_for,
    load_run_view,
    load_snapshot_view,
    local_mirror,
    mirror_seed,
    run_effort,
    with_deep_model,
)
from assay.pipeline.diagram import stage_diagram
from assay.pipeline.feature_context import LINKED_MODE, pending_siblings
from assay.pipeline.grouping import estimate_groups
from assay.pipeline.incremental import IncrementalPlan, record_changes, reused_baseline
from assay.pipeline.merge import stage_merge
from assay.pipeline.pause import pause_run, resume_run
from assay.pipeline.planning import stage_plan
from assay.pipeline.progress import stage_finished, stage_started, stop_unfinished
from assay.pipeline.relocate import (
    MAX_RELOCATIONS,
    PAYLOAD_KEY,
    Lost,
    Recovery,
    earlier_snippet,
    recover_anchors,
)
from assay.pipeline.specialists import (
    clear_agent_runs,
    plan_selection,
    review_call_models,
    review_calls,
    reviewable_files,
    stage_review,
    stage_triage,
)
from assay.pipeline.tracking import stage_track
from assay.pipeline.verify import stage_verify
from assay.pragent import PR_AGENT_SLUG
from assay.review.anchor import Anchor, check_anchor, fingerprint, split_lines
from assay.review.effort import lean_groups, plan_decision, rounds_for
from assay.review.prompts import EXPLAIN_TASK, EXPLAINER, SHARED_PREAMBLE, VERDICT_REASON
from assay.review.schema import (
    EXPLANATION_SCHEMA,
    SHARED_PACK_SCHEMA,
    VERDICT_REASON_SCHEMA,
    ExplanationOutput,
    RawFindingModel,
    parse_items,
)
from assay.review.untrusted import HiddenText, hidden_text, strip_invisible
from assay.review.verdict import AgentFacts, FindingFacts, compute_verdict, risk_severities
from assay.rules import settle_after_verification, stage_rules
from assay.services import Services
from assay.updates import queue_check

SECRET_AGENT = "secret-scan"  # noqa: S105 - an agent name, not a credential
STAGES = (
    "ingest",
    "triage",
    "plan",
    "review",
    "explain",
    "diagram",
    "anchor",
    "merge",
    "track",
    "rules",
    "verify",
    "verdict",
)
ANALYSE_JOB = "analyse"
log = logging.getLogger(__name__)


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


def queue_analysis(
    session: Session,
    services: Services,
    pr: PullRequest,
    *,
    full: bool = False,
    cross_check: bool = False,
) -> AnalysisRun:
    """Queue a run, unless one is already queued or running for this PR.

    After an earlier analysis, a run reviews only what changed since (pipeline.incremental)
    unless `full` asks for everything to be reviewed again. A `cross_check` keeps everything
    and runs the contract agent again, because another PR of the feature changed.
    """
    active = _active_run(session, pr.id)
    if active is not None:
        return active
    settings = services.settings
    limits = spending(session)
    run = AnalysisRun(
        pr_id=pr.id,
        kind="assessment",
        config={
            "cost_cap": limits.cap_usd,
            "ask_above": limits.ask_above_usd,
            "models": {
                "review": services.model("specialist", pr.repo_id),
                "small": services.model("small"),
                "verifier": services.model("verifier", pr.repo_id),
            },
            "effort": settings.review_effort,
            "review_effort": review_effort(session, pr.repo_id, settings.default_repo_effort),
            "mode": LINKED_MODE if cross_check else "full" if full else "incremental",
            # Read once, so turning the setting over does not change a run under way.
            "review_tests": reviews_test_files(session, pr.repo_id),
        },
    )
    # Two requests at once (the update poller and a click) both pass the check above; the
    # index uq_analysis_runs_one_active lets only one run in, and the other uses it.
    try:
        with session.begin_nested():
            session.add(run)
            session.flush()
    except IntegrityError:
        active = _active_run(session, pr.id)
        if active is None:
            raise
        return active
    session.add(Job(type=ANALYSE_JOB, payload={"run_id": run.id}))
    return run


def _active_run(session: Session, pr_id: int) -> AnalysisRun | None:
    return session.scalar(
        select(AnalysisRun).where(
            AnalysisRun.pr_id == pr_id, AnalysisRun.status.in_(ACTIVE_RUN_STATUSES)
        )
    )


# --- running --------------------------------------------------------------------------------


def run_analysis(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        # Done, or cancelled while it waited: nothing to carry on.
        if run.status in (RunStatus.DONE, RunStatus.CANCELLED):
            return
        run.status = RunStatus.RUNNING
        run.error = None
        resume_run(run)
        done = run.stage
    services.events.bump()
    # A limit met by an earlier attempt is not this attempt's.
    services.llm.usage_limit_met(run_id)

    start = STAGES.index(done) + 1 if done in STAGES else 0
    began = time.monotonic()
    current: str | None = None
    met: datetime | None = None
    try:
        for stage in STAGES[start:]:
            current = stage
            if _paused(services, run_id, stage, services.llm.usage_limit_until()):
                return
            stage_started(services, run_id, stage)
            stage_began = time.monotonic()
            try:
                _STAGE_FUNCTIONS[stage](services, run_id)
            finally:
                met = services.llm.usage_limit_met(run_id)
            if _paused(services, run_id, stage, met):
                return
            log.info("run %s: %s took %.1fs", run_id, stage, time.monotonic() - stage_began)
            stage_finished(services, run_id, stage)
            with session_scope(services.sessions) as session:
                _get_run(session, run_id).stage = stage
            services.events.bump()
            if stage == "ingest" and _waits_for_approval(services, run_id):
                services.events.bump()
                return
        log.info("run %s: finished in %.1fs", run_id, time.monotonic() - began)
    except Exception as exc:
        resets_at = _limit_in(exc) or met
        if current is not None and _paused(services, run_id, current, resets_at):
            return
        with session_scope(services.sessions) as session:
            run = _get_run(session, run_id)
            run.status = RunStatus.FAILED
            run.error = f"{type(exc).__name__}: {exc}"[:4000]
            run.finished_at = utcnow()
        stop_unfinished(services, run_id)
        services.events.bump()
        raise


def _paused(services: Services, run_id: int, stage: str, resets_at: datetime | None) -> bool:
    """Pause the run at `stage` when the usage limit holds until `resets_at` (pipeline.pause):
    the stage runs again after the reset, keeping what it finished."""
    if resets_at is None:
        return False
    if not pause_run(services, run_id, stage, resets_at, ANALYSE_JOB):
        return False
    log.info("run %s: paused at %s until %s by the usage limit", run_id, stage, resets_at)
    return True


def _limit_in(exc: BaseException) -> datetime | None:
    """When the usage limit resets, if it is what a stage failed on."""
    return exc.resets_at if isinstance(exc, LimitReachedError) else None


def _waits_for_approval(services: Services, run_id: int) -> bool:
    """Estimate the run's cost; above the threshold, park it until the user decides."""
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        if run.config.get("approved") or run.snapshot_id is None:
            return False
        ask_above = run.config.get("ask_above")
        view = load_run_view(session, run)
        pr = session.get(PullRequest, run.pr_id)
        overrides = dict(pr.agent_overrides) if pr is not None else {}
        snapshot = session.get(PrSnapshot, run.snapshot_id)
        signals = dict(snapshot.signals) if snapshot is not None else {}
        deep = deep_review_for(session, services, run)
        agents = [with_deep_model(a, deep) for a in load_agents(session)]
        linked = len(analysed_members(session, run.pr_id))
        waiting = len(pending_siblings(session, run.pr_id))
        incremental = run.config.get("incremental")
        level = run_effort(session, services, run)
    decided, candidates = plan_selection(
        agents, reviewable_files(view.files), signals, overrides, linked, waiting
    )
    plan = IncrementalPlan.from_json(incremental)
    scope = plan.review_only if plan else None
    pack = context_pack_for(services, view, scope)
    # A large PR is reviewed in groups (pipeline.grouping): the rules' groups, as the model's
    # grouping is not known before it is asked.
    group_chars, grouping_call = estimate_groups(services, view, scope)
    settings = services.settings
    slugs = [d.slug for d in decided if d.run] + [a.slug for a in candidates]
    under_review = [
        f for f in reviewable_files(view.files) if plan is None or f.path in plan.review_only
    ]
    chosen = [a for a in agents if a.slug in slugs]
    # A large PR at low or medium effort: one reviewer call per group, one pass, no plan.
    lean = bool(group_chars) and lean_groups(level)
    guess = estimate(
        len(pack.text),
        review_calls(services, level, chosen, grouped=bool(group_chars)),
        specialist_model=services.model("specialist", view.repo_id),
        verifier_model=services.model("verifier", view.repo_id),
        small_model=services.model("small"),
        max_verifications=settings.max_verifications,
        max_relocations=MAX_RELOCATIONS,
        plan=plan_decision(level, under_review)[0] and not lean,
        second_rounds=0
        if lean
        else sum(rounds_for(level, s) - 1 for s in slugs if s != PR_AGENT_SLUG),
        group_chars=group_chars or None,
        grouping_call=grouping_call,
        review_models=review_call_models(
            services, level, chosen, view.repo_id, grouped=bool(group_chars)
        ),
        advisor_model=(
            services.model("advisor", view.repo_id) if services.llm.uses_claude_code() else ""
        ),
    )
    waits = ask_above is not None and guess.usd > float(ask_above)
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        run.config = {**run.config, "estimate": guess.to_json()}
        if waits:
            run.status = RunStatus.WAITING
    return waits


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


def run_pin(config: dict[str, Any]) -> tuple[str, str] | None:
    """The (base, head) commits a run is pinned to, or None to review the PR as it is now.

    Only the benchmark (assay.bench) pins runs: it reviews each PR at the commits its dataset
    was labelled against, which are usually not the PR's current head.
    """
    pin = config.get("pin")
    if not isinstance(pin, dict):
        return None
    return check_sha(str(pin.get("base_sha", ""))), check_sha(str(pin.get("head_sha", "")))


def stage_ingest(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        pr = session.get(PullRequest, run.pr_id)
        if pr is None:  # pragma: no cover - foreign key
            raise PipelineError("pull request missing")
        repo = pr.repo
        ref = PrRef(repo.owner, repo.name, pr.number)
        remote_url, seed = repo.remote_url, mirror_seed(repo)
        pin = run_pin(run.config)

    with services.github(ref.owner) as rest:
        reader = GitHubReader(rest)
        mirror = services.mirror(ref.owner, ref.repo, remote_url, network=True)
        mirror.ensure(seed_from=seed)
        info = fetch_head(reader, mirror, ref, pin)
        if not mirror.has_commit(info.base_sha):
            raise PipelineError(f"base commit {info.base_sha[:12]} not found after fetching")
        merge_base = mirror.merge_base(info.base_sha, info.head_sha)
        files = mirror.diff(merge_base, info.head_sha)
        mirror.pin(info.head_sha)
        call_sites = call_sites_at_head(mirror, files, info.head_sha)
        co_change = companions(
            mirror.history_files(merge_base, HISTORY_COMMITS), [f.path for f in files]
        )
        # A pinned run reviews a past commit: the PR's threads were written later, and for the
        # benchmark they are the answers, so they are left out.
        comments = reader.review_comments(ref) if pin is None else []
        ci_status, context = read_ci_and_issues(reader, ref, info)

    signals = compute_signals(files, ci_status)
    signals["call_sites"] = call_sites
    signals["co_change"] = co_change
    signals.update(context)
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
        record_changes(session, run, snapshot)

        store_threads(session, pr.id, comments)


def fetch_head(
    reader: GitHubReader, mirror: Mirror, ref: PrRef, pin: tuple[str, str] | None
) -> PullInfo:
    """The PR as GitHub has it, with its head (or the pinned commits) fetched into the mirror."""
    info = reader.pull(ref)
    if pin is not None:
        # The title and description still come from GitHub; the code is the pinned pair.
        info = replace(info, base_sha=pin[0], head_sha=pin[1])
        mirror.fetch_commits([sha for sha in pin if not mirror.has_commit(sha)])
        if not mirror.has_commit(info.head_sha):
            raise PipelineError(f"pinned head {info.head_sha[:12]} not found after fetching")
        return info
    mirror.fetch_pull(ref.number, info.base_ref)
    if not mirror.has_commit(info.head_sha):
        # The PR moved between the API read and the fetch: read again once.
        info = reader.pull(ref)
        mirror.fetch_pull(ref.number, info.base_ref)
        if not mirror.has_commit(info.head_sha):
            raise PipelineError(f"head commit {info.head_sha[:12]} not found after fetching")
    return info


def read_ci_and_issues(
    reader: GitHubReader, ref: PrRef, info: PullInfo
) -> tuple[str, dict[str, Any]]:
    """CI on the head commit and the issues the PR closes: review context (github.ci)."""
    report = reader.ci_report(ref, info.head_sha)
    issues, problem = reader.linked_issues(ref, info.body)
    return report.status, {
        "ci": report.to_json(),
        "linked_issues": [issue.to_json() for issue in issues],
        "linked_issues_problem": problem,
    }


def call_sites_at_head(
    mirror: Mirror, files: list[DiffFile], head_sha: str
) -> list[dict[str, Any]]:
    def read_head(path: str) -> list[str] | None:
        content = mirror.read_file(head_sha, path)
        return split_lines(content) if content is not None else None

    def grep(name: str) -> list[GrepHit]:
        hits, _truncated = mirror.grep(head_sha, name, word=True, limit=TOO_COMMON * 3)
        return hits

    return find_call_sites(files, read_head, grep)


def _update_pr(pr: PullRequest, info: PullInfo, ci_status: str) -> None:
    pr.title = info.title
    pr.body = info.body
    pr.author = info.author
    pr.state = info.state
    pr.draft = info.draft
    pr.base_ref = info.base_ref
    pr.head_ref = info.head_ref
    pr.head_sha = info.head_sha
    pr.remote_head_sha = info.head_sha
    pr.base_sha = info.base_sha
    pr.additions = info.additions
    pr.deletions = info.deletions
    pr.changed_files = info.changed_files
    pr.ci_status = ci_status
    if info.html_url:
        pr.url = info.html_url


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


_MAX_CLAIMS = 8
_MAX_BEYOND = 5


def stage_explain(services: Services, run_id: int) -> None:
    """Never fails the run: without an explanation the review is still complete."""
    if _keep_explanation(services, run_id):
        return
    if over_cap(services, run_id):
        with session_scope(services.sessions) as session:
            session.execute(delete(Explanation).where(Explanation.run_id == run_id))
            session.add(Explanation(run_id=run_id, error=f"skipped: {OVER_CAP}"))
        return
    with session_scope(services.sessions) as session:
        view = load_run_view(session, _get_run(session, run_id))
    pack = context_pack_for(services, view)
    request = LlmRequest(
        purpose="explain",
        model=services.model("specialist", view.repo_id),
        system=[
            SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True),
            SystemBlock(EXPLAINER),
        ],
        user=EXPLAIN_TASK,
        schema=EXPLANATION_SCHEMA,
        shared_schema=SharedSchema("explanation", SHARED_PACK_SCHEMA),
        max_tokens=16000,
        effort="medium",
        run_id=run_id,
    )
    explanation = Explanation(run_id=run_id)
    summary: str | None = None
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        explanation.error = str(exc)
    else:
        if result.refused or result.data is None:
            explanation.error = "the model declined to explain this PR"
        else:
            output = ExplanationOutput.model_validate(result.data)
            summary = output.summary.strip() or None
            explanation.why = output.why.strip()
            explanation.how = output.how.strip()
            explanation.walkthrough = order_walkthrough(
                output, pack.files_included, pack.files_skipped
            )
            explanation.intent = {
                "claims": [c.model_dump() for c in output.claims[:_MAX_CLAIMS] if c.claim.strip()],
                "beyond": [b.strip() for b in output.beyond[:_MAX_BEYOND] if b.strip()],
            }
    with session_scope(services.sessions) as session:
        session.execute(delete(Explanation).where(Explanation.run_id == run_id))
        session.add(explanation)
        if explanation.error is None:
            _get_run(session, run_id).summary = summary


def _keep_explanation(services: Services, run_id: int) -> bool:
    """A cross-check keeps the explanation and summary of the run it builds on."""
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        baseline_id = reused_baseline(run.config)
        if baseline_id is None:
            return False
        earlier = session.scalar(select(Explanation).where(Explanation.run_id == baseline_id))
        baseline = session.get(AnalysisRun, baseline_id)
        if earlier is None or baseline is None:
            return False
        session.execute(delete(Explanation).where(Explanation.run_id == run_id))
        session.add(
            Explanation(
                run_id=run_id,
                why=earlier.why,
                how=earlier.how,
                walkthrough=list(earlier.walkthrough),
                error=earlier.error,
            )
        )
        run.summary = baseline.summary
    return True


# --- stage 6: anchor check ------------------------------------------------------------------


def _earlier_choices(session: Session, pr_id: int, run_id: int) -> tuple[set[str], set[str]]:
    """The fingerprints you dismissed in any earlier run of the PR, and those you picked for
    your review at the last finished one (an older run can hold a pick you have since dropped)."""
    dismissed: set[str] = set()
    for own, folded in session.execute(
        select(Finding.fingerprint, Finding.fingerprints).where(
            Finding.pr_id == pr_id,
            Finding.run_id != run_id,
            Finding.state == FindingState.DISMISSED,
        )
    ):
        dismissed.update([own, *folded])
    shortlisted: set[str] = set()
    previous = session.scalar(
        select(AnalysisRun.id)
        .where(
            AnalysisRun.pr_id == pr_id,
            AnalysisRun.id != run_id,
            AnalysisRun.status == RunStatus.DONE,
        )
        .order_by(AnalysisRun.id.desc())
        .limit(1)
    )
    for own, folded in session.execute(
        select(Finding.fingerprint, Finding.fingerprints).where(
            Finding.run_id == previous, Finding.shortlisted.is_(True)
        )
    ):
        shortlisted.update([own, *folded])
    return dismissed, shortlisted


def stage_anchor(services: Services, run_id: int) -> None:
    snapshot_id = _snapshot_id(services, run_id)
    with session_scope(services.sessions) as session:
        view = load_snapshot_view(session, snapshot_id)
        snapshot = session.get(PrSnapshot, snapshot_id)
        committed = list(snapshot.signals.get("committed_secrets", [])) if snapshot else []
        rows = list(
            session.execute(
                select(
                    AgentRun.id,
                    AgentRun.agent_slug,
                    AgentRun.agent_version,
                    RawFinding.id,
                    RawFinding.payload,
                )
                .join(RawFinding, RawFinding.agent_run_id == AgentRun.id)
                .where(AgentRun.run_id == run_id, AgentRun.agent_slug != SECRET_AGENT)
                .order_by(RawFinding.id)
            )
        )
        dismissed, shortlisted = _earlier_choices(session, view.pr_id, run_id)

    read_lines = LineReader(local_mirror(services, view), view)
    parsed: list[tuple[dict[str, Any], RawFindingModel, Anchor, int, dict[str, Any]]] = []
    dropped: Counter[int] = Counter()
    for agent_run_id, slug, version, raw_id, payload in rows:
        try:
            raw = RawFindingModel.model_validate(payload)
        except ValidationError:
            dropped[agent_run_id] += 1
            continue
        source = {"agent": slug, "agent_version": version}
        parsed.append((source, raw, anchor_raw(view, raw, read_lines), raw_id, payload))
    # Findings whose quote is not in the named file get the fallbacks before being demoted.
    lost = [index for index, item in enumerate(parsed) if not item[2].anchored]
    outcome = recover_anchors(
        services,
        run_id,
        [Lost(parsed[i][1], earlier_snippet(parsed[i][4])) for i in lost],
        view.files_by_path,
        read_lines,
    )
    recovered = dict(zip(lost, outcome.recoveries, strict=True))
    # The model's answers stay on the raw findings, so a re-analysis that carries them forward
    # checks the answer again instead of asking again.
    answers = {parsed[lost[i]][3]: snippet for i, snippet in outcome.answers.items()}
    findings = [
        build_finding(view, raw, anchor, source, recovered.get(index))
        for index, (source, raw, anchor, _, _) in enumerate(parsed)
    ]
    resolve_other_sides(services, view, findings)
    findings += _secret_findings(view, committed)
    findings += hidden_text_findings(view)

    with session_scope(services.sessions) as session:
        session.execute(delete(Finding).where(Finding.run_id == run_id))
        clear_agent_runs(session, run_id, [SECRET_AGENT])
        run = _get_run(session, run_id)
        run.config = {**run.config, "relocation": outcome.record.to_json()}
        for raw_id, snippet in answers.items():
            row = session.get(RawFinding, raw_id)
            if row is not None:
                row.payload = {**row.payload, PAYLOAD_KEY: {"snippet": snippet}}
        scanned_at = utcnow()
        session.add(
            AgentRun(
                run_id=run_id,
                agent_slug=SECRET_AGENT,
                required=False,
                status=AgentRunStatus.DONE,
                started_at=scanned_at,
                finished_at=scanned_at,
                selection_reason="always runs; local pattern scan, no model",
                selected_by="rule",
                categories=["security"],
                categories_checked=["security"],
                files_examined=[f.path for f in view.files if not f.binary],
            )
        )
        for agent_run_id, count in dropped.items():
            agent_run = session.get(AgentRun, agent_run_id)
            if agent_run is not None and count:
                dropped_note = f"{count} malformed finding(s) dropped"
                if dropped_note not in (agent_run.error or ""):
                    # After any note the review stage left, such as a repaired answer.
                    agent_run.error = "; ".join(filter(None, [agent_run.error, dropped_note]))
        for finding in findings:
            finding.run_id = run_id
            finding.pr_id = view.pr_id
            finding.fingerprints = [finding.fingerprint]
            if finding.fingerprint in dismissed:
                finding.state = FindingState.DISMISSED
            if finding.fingerprint in shortlisted:
                finding.shortlisted = True
            session.add(finding)


def anchor_agent_findings(
    view: SnapshotView,
    raws: list[dict[str, Any]],
    read_lines: LineReader,
    source: dict[str, Any],
) -> tuple[list[Finding], int]:
    """Findings anchored where the agent pointed, without the fallbacks (used by prompt trials)."""
    models, dropped = parse_items(RawFindingModel, raws)
    findings = [
        build_finding(view, raw, anchor_raw(view, raw, read_lines), source) for raw in models
    ]
    return findings, dropped


def anchor_raw(view: SnapshotView, raw: RawFindingModel, read_lines: LineReader) -> Anchor:
    return check_anchor(
        path=raw.path,
        side=DiffSide(raw.side),
        start_line=raw.start_line,
        end_line=raw.end_line,
        quote=raw.quote,
        diff_files=view.files_by_path,
        read_lines=read_lines,
    )


def build_finding(
    view: SnapshotView,
    raw: RawFindingModel,
    anchor: Anchor,
    source: dict[str, Any],
    recovery: Recovery | None = None,
) -> Finding:
    """The finding for an agent's raw finding, at its anchor or where a fallback found it."""
    quote = raw.quote
    evidence: dict[str, Any] = {}
    if recovery is not None:
        anchor, quote = recovery.anchor, recovery.quote
        tier, basis = ConfidenceTier.LIKELY, recovery.basis
        # How the anchor was found stays inspectable next to the code it now points at.
        evidence = {"anchored_by": recovery.method, "agent_path": raw.path}
        if quote != raw.quote:
            evidence["agent_quote"] = raw.quote
    elif anchor.status is AnchorStatus.EXACT:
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
    if raw.suggested_fix is not None and anchor.anchored and anchor.side is DiffSide.RIGHT:
        fix = {
            "start_line": anchor.start_line,
            "end_line": anchor.end_line,
            "code": raw.suggested_fix.code,
        }
    return Finding(
        category=raw.category,
        severity=Severity(raw.severity),
        confidence_tier=tier,
        confidence_basis=basis,
        title=raw.title[:500],
        why_it_matters=raw.why_it_matters,
        detail=raw.detail,
        path=anchor.path,
        side=Side(anchor.side.value),
        start_line=anchor.start_line,
        end_line=anchor.end_line,
        head_sha=view.head_sha,
        in_diff=anchor.in_diff,
        anchor_status=anchor.status,
        evidence=[
            {
                "path": anchor.path,
                "start_line": anchor.start_line,
                "end_line": anchor.end_line,
                "quote": quote,
                **evidence,
            }
        ],
        assumptions=raw.assumptions,
        suggested_fix=fix,
        sources=[dict(source)],
        verification={"status": "not_run"},
        fingerprint=fingerprint(view.full_name, anchor.path, quote, raw.category),
        related=(
            {**raw.other_side.model_dump(), "fix_in": raw.fix_in or "this"}
            if raw.other_side is not None
            else None
        ),
    )


def resolve_other_sides(services: Services, view: SnapshotView, findings: list[Finding]) -> None:
    """Tie each contract finding's other side to the linked PR and check its quote there.

    An other side in a repository that has no PR in the change set is dropped: the reviewer
    could not open it, and the model may have invented it.
    """
    wanted = [f for f in findings if f.related]
    if not wanted:
        return
    with services.sessions() as session:
        members = {
            other.repo.full_name.lower(): (
                other.id,
                other.number,
                load_snapshot_view(session, s.id),
            )
            for other, s in analysed_members(session, view.pr_id)
        }
    readers: dict[str, LineReader] = {}
    for finding in wanted:
        side = dict(finding.related or {})
        member = members.get(str(side.get("repo", "")).lower())
        if member is None:
            finding.related = None
            continue
        pr_id, number, other = member
        if other.full_name not in readers:
            readers[other.full_name] = LineReader(local_mirror(services, other), other)
        anchor = check_anchor(
            path=str(side["path"]),
            side=DiffSide.RIGHT,
            start_line=int(side["start_line"]),
            end_line=max(int(side["start_line"]), int(side["end_line"])),
            quote=str(side.get("quote", "")),
            diff_files=other.files_by_path,
            read_lines=readers[other.full_name],
        )
        finding.related = {
            **side,
            "repo": other.full_name,
            "pr_id": pr_id,
            "number": number,
            "start_line": anchor.start_line or side["start_line"],
            "end_line": anchor.end_line or side["end_line"],
            "anchored": anchor.anchored,
            "in_diff": anchor.in_diff,
        }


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


def hidden_text_findings(view: SnapshotView) -> list[Finding]:
    """Characters a reader cannot see, in the PR's text or its added lines.

    Unicode tag characters spell out text no one sees; bidirectional controls make code read
    differently from how it runs ("Trojan Source"). The model never receives them (llm.gateway
    removes them), so this finding is how the reviewer learns they were there.
    """
    findings: list[Finding] = []
    text = hidden_text(f"{view.title}\n{view.body}")
    if text.tag_chars or text.bidi or text.zero_width:
        findings.append(
            _hidden_finding(
                view,
                None,
                None,
                "Hidden characters in the PR's title or description",
                text,
                f"title-and-description:{text.smuggled}",
            )
        )
    for diff_file in view.files:
        for hunk in diff_file.hunks:
            for line in hunk.lines:
                if line.kind is not LineKind.ADD or line.new_no is None:
                    continue
                found = hidden_text(line.text)
                if found:
                    findings.append(
                        _hidden_finding(
                            view,
                            diff_file.path,
                            line.new_no,
                            f"Hidden characters in {diff_file.path}",
                            found,
                            strip_invisible(line.text),
                        )
                    )
                    break  # one finding per file: the first line shows the pattern
            else:
                continue
            break
    return findings


def _hidden_finding(
    view: SnapshotView,
    path: str | None,
    line: int | None,
    title: str,
    found: HiddenText,
    quote: str,
) -> Finding:
    serious = found.tag_chars or found.bidi
    where = f"Line {line} of {path}" if path else "The PR's title or description"
    return Finding(
        category="security",
        severity=Severity.HIGH if serious else Severity.LOW,
        confidence_tier=ConfidenceTier.CONFIRMED,
        confidence_basis="found by a character scan; the characters are there",
        title=title,
        why_it_matters=(
            "Text a reviewer cannot see can carry instructions to an AI reviewer, or make code "
            "read differently from how it runs."
            if serious
            else "Zero-width characters are invisible in review and can make two names look the "
            "same."
        ),
        detail=f"{where} has " + "; ".join(found.describe()) + ".",
        path=path,
        side=Side.RIGHT if path else None,
        start_line=line,
        end_line=line,
        head_sha=view.head_sha,
        in_diff=path is not None,
        anchor_status=AnchorStatus.EXACT,
        evidence=(
            [{"path": path, "start_line": line, "end_line": line, "quote": quote}] if path else []
        ),
        assumptions=[],
        suggested_fix=None,
        sources=[{"agent": SECRET_AGENT}],
        verification={"status": "deterministic"},
        fingerprint=fingerprint(view.full_name, path or "", quote, "security"),
    )


# --- stage 8: verdict -----------------------------------------------------------------------


def stage_verdict(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        settle_after_verification(session, run_id)
    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        finding_facts = [
            FindingFacts(f.category, f.severity, f.confidence_tier, f.state, f.title)
            for f in run.findings
        ]
        agents = [agent_facts(a) for a in run.agent_runs]

    verdict, reasons = compute_verdict(finding_facts, agents)
    reason = _verdict_sentence(services, run_id, verdict, reasons, finding_facts)
    with services.sessions() as session:
        run = _get_run(session, run_id)
        view = load_snapshot_view(session, _snapshot_id(services, run_id))
        moves = draft_carry.plan(session, local_mirror(services, view), run)

    with session_scope(services.sessions) as session:
        run = _get_run(session, run_id)
        # In the same transaction as "done": drafts follow the snapshot the user now sees.
        carried = draft_carry.apply(session, moves, run_id)
        run.verdict = verdict
        run.verdict_reason = reason
        run.status = RunStatus.DONE
        run.config = {**run.config, "drafts_carried": carried}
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
        open_severities = risk_severities(run.findings)
        pr.severity_counts = dict(Counter(open_severities))
        snapshot = session.get(PrSnapshot, run.snapshot_id) if run.snapshot_id else None
        pr.risk_score = risk_score(snapshot.signals if snapshot else {}, open_severities)
        if pr.my_status is MyStatus.NEW:
            pr.my_status = MyStatus.ANALYSED
        # This analysis is now the baseline for change tracking. What was recorded against the
        # previous one no longer applies; if the PR moved on while it ran, look again.
        pr.update_info = None
        if snapshot is not None and pr.remote_head_sha not in (None, snapshot.head_sha):
            queue_check(session, [pr.id])


def agent_facts(agent: AgentRun) -> AgentFacts:
    """Verdict inputs for an agent run. Only files left out for size (over budget) or because
    their review group failed or was not run reduce coverage; secret, binary and generated
    files are never reviewed by design."""
    over_budget = {
        s["path"]: s["reason"]
        for s in agent.files_skipped
        if reduces_coverage(str(s.get("reason", "")))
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
        reason=agent.selection_reason,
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
    if over_cap(services, run_id):
        return fallback
    top = sorted(
        (f for f in findings if f.state in LIVE_FINDING_STATES),
        key=lambda f: -_SEVERITY_ORDER[f.severity],
    )[:8]
    payload = {
        "verdict": VERDICT_LABELS[verdict],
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
        model=services.model("small"),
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


VERDICT_LABELS = {
    Verdict.NEEDS_CHANGES: "Needs changes",
    Verdict.CAREFUL_LOOK: "Needs a careful look",
    Verdict.SAFE: "Safe to approve",
}


def _fallback_sentence(verdict: Verdict, reasons: list[str]) -> str:
    return f"{VERDICT_LABELS[verdict]}: {'; '.join(reasons[:3])}."


_STAGE_FUNCTIONS: dict[str, Callable[[Services, int], None]] = {
    "ingest": stage_ingest,
    "triage": stage_triage,
    "plan": stage_plan,
    "review": stage_review,
    "explain": stage_explain,
    "diagram": stage_diagram,
    "anchor": stage_anchor,
    "merge": stage_merge,
    "track": stage_track,
    "rules": stage_rules,
    "verify": stage_verify,
    "verdict": stage_verdict,
}
