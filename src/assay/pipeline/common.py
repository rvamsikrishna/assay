"""Helpers shared by the pipeline stages."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.agent_registry import AgentConfig
from assay.analysis.context_pack import (
    ContextPack,
    PackExtras,
    PackGroup,
    PrDescription,
    build_context_pack,
    skip_reason,
)
from assay.analysis.conventions import read_conventions
from assay.analysis.paths import is_test_path
from assay.app_settings import checklists_enabled, review_effort, review_instructions
from assay.db.models import AnalysisRun, KnowledgeNote, PrSnapshot, PullRequest, Repo, RunStatus
from assay.git.diff_parse import DiffFile, DiffSide
from assay.git.mirror import Mirror, MirrorError
from assay.github.urls import PrRef
from assay.llm.gateway import SystemBlock
from assay.pipeline.feature_context import focus_for, related_digest
from assay.review.agents import REQUIRED_SLUGS
from assay.review.anchor import split_lines
from assay.review.checklists import read_project_rules
from assay.review.effort import AUTO, DEFAULT_LEVEL, auto_level, deep_review
from assay.review.prompts import SHARED_PREAMBLE
from assay.services import Services


class PipelineError(Exception):
    pass


@dataclass(frozen=True)
class SnapshotView:
    """A detached copy of what a stage needs, so no session stays open during network calls."""

    pr_id: int
    repo_id: int
    repo_owner: str
    repo_name: str
    remote_url: str
    instructions: str
    number: int
    title: str
    body: str
    author: str
    base_ref: str
    head_ref: str
    snapshot_id: int
    head_sha: str
    merge_base_sha: str
    files: list[DiffFile]
    # References outside the diff to changed symbols, found at ingest (analysis.call_sites).
    call_sites: list[dict[str, Any]] = field(default_factory=list)
    # CI results and linked issues read at ingest (github.ci), as stored in the signals.
    ci: dict[str, Any] | None = None
    linked_issues: list[dict[str, Any]] = field(default_factory=list)
    linked_issues_problem: str | None = None
    # Files that usually change with the changed ones but are not in the PR (co_change).
    co_change: list[dict[str, Any]] = field(default_factory=list)
    # The repository's setting "Use language checklists" (review.checklists).
    use_checklists: bool = True

    @property
    def full_name(self) -> str:
        return f"{self.repo_owner}/{self.repo_name}"

    @property
    def ref(self) -> PrRef:
        return PrRef(self.repo_owner, self.repo_name, self.number)

    @property
    def files_by_path(self) -> dict[str, DiffFile]:
        return {f.path: f for f in self.files}


def load_snapshot_view(session: Session, snapshot_id: int) -> SnapshotView:
    snapshot = session.get(PrSnapshot, snapshot_id)
    if snapshot is None:
        raise PipelineError(f"snapshot {snapshot_id} not found")
    pr: PullRequest = snapshot.pull_request
    repo: Repo = pr.repo
    return SnapshotView(
        pr_id=pr.id,
        repo_id=repo.id,
        repo_owner=repo.owner,
        repo_name=repo.name,
        remote_url=repo.remote_url,
        instructions=review_instructions(session, repo),
        number=pr.number,
        title=pr.title,
        body=pr.body,
        author=pr.author,
        base_ref=pr.base_ref,
        head_ref=pr.head_ref,
        snapshot_id=snapshot.id,
        head_sha=snapshot.head_sha,
        merge_base_sha=snapshot.merge_base_sha,
        files=[DiffFile.from_json(f) for f in snapshot.files],
        call_sites=list(snapshot.signals.get("call_sites", [])),
        ci=snapshot.signals.get("ci"),
        linked_issues=list(snapshot.signals.get("linked_issues", [])),
        linked_issues_problem=snapshot.signals.get("linked_issues_problem"),
        co_change=list(snapshot.signals.get("co_change", [])),
        use_checklists=checklists_enabled(session, repo.id),
    )


TEST_FILE_SKIPPED = "test file; this repository's reviews leave test files out"


def load_run_view(session: Session, run: AnalysisRun) -> SnapshotView:
    """The run's snapshot as the run reviews it: with test and spec files left out when the
    run was queued with the repository's reviews skipping them (`review_tests`). Runs from
    before the setting existed reviewed them."""
    if run.snapshot_id is None:
        raise PipelineError("run has no snapshot; ingest did not finish")
    view = load_snapshot_view(session, run.snapshot_id)
    if run.config.get("review_tests", True):
        return view
    files = [
        replace(f, excluded=TEST_FILE_SKIPPED) if is_test_path(f.path) else f for f in view.files
    ]
    return replace(view, files=files)


def local_mirror(services: Services, view: SnapshotView) -> Mirror:
    return services.mirror(view.repo_owner, view.repo_name, view.remote_url)


class LineReader:
    """Cached file lines at the head (RIGHT) or merge base (LEFT)."""

    def __init__(self, mirror: Mirror, view: SnapshotView) -> None:
        self._mirror = mirror
        self._view = view
        self._cache: dict[tuple[DiffSide, str], list[str] | None] = {}

    def __call__(self, side: DiffSide, path: str) -> list[str] | None:
        key = (side, path)
        if key not in self._cache:
            sha = self._view.head_sha if side is DiffSide.RIGHT else self._view.merge_base_sha
            try:
                content = self._mirror.read_file(sha, path)
            except MirrorError:
                # A path a model wrote (with "..", say) that the mirror refuses: no lines, so
                # the finding goes unanchored instead of failing the whole run.
                content = None
            self._cache[key] = split_lines(content) if content is not None else None
        return self._cache[key]


def knowledge_for(session: Session, repo_id: int) -> list[str]:
    """Workspace notes, then this repository's notes, oldest first: a stable order for caching."""
    notes = session.scalars(
        select(KnowledgeNote)
        .where((KnowledgeNote.repo_id.is_(None)) | (KnowledgeNote.repo_id == repo_id))
        .order_by(KnowledgeNote.repo_id.is_not(None), KnowledgeNote.id)
    )
    return [note.text for note in notes]


def context_pack_for(
    services: Services,
    view: SnapshotView,
    review_only: frozenset[str] | None = None,
    group: PackGroup | None = None,
    only: frozenset[str] | None = None,
) -> ContextPack:
    mirror = local_mirror(services, view)
    with services.sessions() as session:
        notes = knowledge_for(session, view.repo_id)
        focus = focus_for(session, view.pr_id)
        related = related_digest(session, view.pr_id)

    def read_base(path: str) -> bytes | None:
        return mirror.read_file(view.merge_base_sha, path)

    conventions = read_conventions(read_base)
    return build_context_pack(
        PrDescription(
            title=view.title,
            body=view.body,
            author=view.author,
            base_ref=view.base_ref,
            head_ref=view.head_ref,
            repo_full_name=view.full_name,
        ),
        view.files,
        lambda path: mirror.read_file(view.head_sha, path),
        PackExtras(
            repo_instructions=view.instructions,
            knowledge_notes=notes,
            conventions=conventions,
            project_rules=read_project_rules(read_base),
            checklists=view.use_checklists,
            call_sites=view.call_sites,
            ci=view.ci,
            linked_issues=view.linked_issues,
            linked_issues_problem=view.linked_issues_problem,
            co_change=view.co_change,
            review_focus=focus,
            related_changes=related,
        ),
        max_chars=services.settings.max_context_chars,
        review_only=review_only,
        group=group,
        only=only,
    )


def pack_system(pack: ContextPack) -> list[SystemBlock]:
    """A pack as cached system blocks: the part every pack of the PR shares, then its own part
    (a group's files). Each group's request then reads the shared part from the cache another
    group wrote, through the API; Claude Code caches its system prompt as one piece."""
    if not pack.shared_chars or not pack.own:
        return [SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True)]
    return [
        SystemBlock(SHARED_PREAMBLE + "\n" + pack.shared, cache=True),
        SystemBlock(pack.own, cache=True),
    ]


def run_effort(session: Session, services: Services, run: AnalysisRun) -> str:
    """The review effort a run uses (review.effort): chosen when it was queued, so a resumed
    run and its cost estimate agree; else the repository's setting now."""
    return effort_choice(session, services, run)[0]


def effort_choice(session: Session, services: Services, run: AnalysisRun) -> tuple[str, str | None]:
    """The run's review effort, and why when Auto chose it from the PR's changes (the same
    snapshot always gives the same answer)."""
    level = run.config.get("review_effort")
    if not isinstance(level, str):
        pr = session.get(PullRequest, run.pr_id)
        default = services.settings.default_repo_effort
        level = review_effort(session, pr.repo_id, default) if pr is not None else default
    if level != AUTO:
        return level, None
    if run.snapshot_id is None:
        return DEFAULT_LEVEL, "the PR's changes are not known yet"
    return auto_level(*_auto_inputs(session, run))


def _auto_inputs(session: Session, run: AnalysisRun) -> tuple[list[DiffFile], list[str]]:
    """What Auto decides from: the reviewable files and the sensitive areas they touch."""
    view = load_run_view(session, run)
    snapshot = session.get(PrSnapshot, run.snapshot_id) if run.snapshot_id else None
    sensitive = (snapshot.signals or {}).get("sensitive", {}) if snapshot is not None else {}
    files = [f for f in view.files if skip_reason(f) is None]
    return files, sorted(sensitive) if isinstance(sensitive, dict) else []


@dataclass(frozen=True)
class DeepReview:
    """Auto's choice to review a risky PR's security and correctness on a stronger model."""

    model: str
    slugs: tuple[str, ...]
    reason: str

    def to_json(self) -> dict[str, Any]:
        return {"model": self.model, "agents": list(self.slugs), "reason": self.reason}


def deep_review_for(session: Session, services: Services, run: AnalysisRun) -> DeepReview | None:
    """The run's deep review, when its effort is Auto and the PR is risky; else None."""
    level, auto = effort_choice(session, services, run)
    if auto is None or run.snapshot_id is None:
        return None
    files, sensitive = _auto_inputs(session, run)
    reason = deep_review(level, files, sensitive)
    if reason is None:
        return None
    pr = session.get(PullRequest, run.pr_id)
    repo_id = pr.repo_id if pr is not None else None
    model = services.model("deep", repo_id)
    # Deep reviews on the reviewers' own model change nothing, so the plan does not claim one.
    if model == services.model("specialist", repo_id):
        return None
    return DeepReview(model, REQUIRED_SLUGS, reason)


def repo_of_run(services: Services, run_id: int | None) -> int | None:
    """The repository a run reviews, for its models (Services.model); None without a run."""
    if run_id is None:
        return None
    with services.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        pr = session.get(PullRequest, run.pr_id) if run is not None else None
        return pr.repo_id if pr is not None else None


def with_deep_model(agent: AgentConfig, deep: DeepReview | None) -> AgentConfig:
    """The agent as the run asks it: on the deep model when Auto chose one for it, unless the
    user gave the agent a model of its own."""
    if deep is None or agent.model_override or agent.slug not in deep.slugs:
        return agent
    return replace(agent, model_override=deep.model)


def mirror_seed(repo: Repo) -> Path | None:
    return Path(repo.local_clone_path) if repo.local_clone_path else None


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
