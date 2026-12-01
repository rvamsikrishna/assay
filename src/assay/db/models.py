"""Phase 1 tables (PLAN.md section 3). Later phases add tables through new migrations.

Every user-owned table carries `user_id` (always 1 for now) so multi-user is not ruled out.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any, ClassVar, Final

from sqlalchemy import (
    JSON,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from assay.db.types import UTCDateTime, utcnow

LOCAL_USER_ID = 1


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: UTCDateTime(),
        dict[str, Any]: JSON(),
        list[Any]: JSON(),
    }


def _enum(cls: type[StrEnum]) -> Enum:
    return Enum(
        cls,
        native_enum=False,
        create_constraint=False,
        length=32,
        values_callable=lambda members: [m.value for m in members],
        validate_strings=True,
    )


class MyStatus(StrEnum):
    NEW = "new"
    ANALYSED = "analysed"
    IN_REVIEW = "in_review"
    POSTED = "posted"
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"
    IGNORED = "ignored"


class Priority(StrEnum):
    """How soon you want to look at a PR; yours to set, independent of the risk score."""

    URGENT = "urgent"
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    # A large PR whose estimated cost needs the user's go-ahead before any model call.
    WAITING = "waiting"
    DONE = "done"
    FAILED = "failed"
    # Skipped by the user at the estimate, or stopped by the user while paused.
    CANCELLED = "cancelled"
    # Stopped by the plan's usage limit; its job carries on after the reset (pipeline.pause).
    PAUSED = "paused"


# A run that is not over: at most one per PR (the index uq_analysis_runs_one_active).
ACTIVE_RUN_STATUSES: Final = (
    RunStatus.QUEUED,
    RunStatus.RUNNING,
    RunStatus.WAITING,
    RunStatus.PAUSED,
)


class AgentRunStatus(StrEnum):
    # Planned by triage, not started yet.
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"
    REFUSED = "refused"
    PARTIAL = "partial"

    @property
    def finished(self) -> bool:
        return self not in (AgentRunStatus.QUEUED, AgentRunStatus.RUNNING)


class Verdict(StrEnum):
    NEEDS_CHANGES = "needs_changes"
    CAREFUL_LOOK = "careful_look"
    SAFE = "safe"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NIT = "nit"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK = {
    Severity.CRITICAL: 4,
    Severity.HIGH: 3,
    Severity.MEDIUM: 2,
    Severity.LOW: 1,
    Severity.NIT: 0,
}


class ConfidenceTier(StrEnum):
    CONFIRMED = "confirmed"
    LIKELY = "likely"
    SPECULATIVE = "speculative"


class AnchorStatus(StrEnum):
    EXACT = "exact"
    RELOCATED = "relocated"
    UNANCHORED = "unanchored"


class FindingState(StrEnum):
    OPEN = "open"
    DISMISSED = "dismissed"
    # Refuted by the verification pass; kept and shown apart, never deleted.
    REJECTED = "rejected"
    CONVERTED = "converted"
    FIXED = "fixed"
    OUTDATED = "outdated"
    # Hidden by one of the user's dismissal rules (assay.rules); counted and viewable.
    SUPPRESSED = "suppressed"
    # One of the testing agent's smaller points, listed in the run's "Test gaps" finding instead
    # of standing alone (pipeline.merge.fold_test_gaps).
    FOLDED = "folded"


# A problem still in the code: open, or posted as a comment (posting does not fix it).
LIVE_FINDING_STATES: Final = (FindingState.OPEN, FindingState.CONVERTED)


class DraftOrigin(StrEnum):
    FINDING = "finding"
    REVIEW_GENERATION = "review_generation"
    MANUAL = "manual"


class DraftState(StrEnum):
    DRAFT = "draft"
    SELECTED = "selected"
    DISCARDED = "discarded"
    POSTED = "posted"
    OUTDATED = "outdated"


class Side(StrEnum):
    LEFT = "LEFT"
    RIGHT = "RIGHT"


class ReviewEvent(StrEnum):
    COMMENT = "COMMENT"
    APPROVE = "APPROVE"
    REQUEST_CHANGES = "REQUEST_CHANGES"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Repo(Base):
    __tablename__ = "repos"
    __table_args__ = (UniqueConstraint("user_id", "owner", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    owner: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(100))
    remote_url: Mapped[str] = mapped_column(String(500))
    mirror_path: Mapped[str] = mapped_column(String(1000))
    local_clone_path: Mapped[str | None] = mapped_column(String(1000))
    instructions: Mapped[str] = mapped_column(Text, default="")
    # A display threshold (review.strictness); never stops an agent running. None follows the
    # default in Settings > Reviews (app_settings.repo_strictness).
    strictness: Mapped[str | None] = mapped_column(String(32), default=None)
    # Learned from GitHub when the repository is first read outside a PR (service map reads).
    default_branch: Mapped[str | None] = mapped_column(String(255))
    # Whether functions from this repository's PRs may be run in the sandbox (assay.probe).
    probing_enabled: Mapped[bool] = mapped_column(default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    pull_requests: Mapped[list[PullRequest]] = relationship(back_populates="repo")

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


class PullRequest(Base):
    __tablename__ = "pull_requests"
    __table_args__ = (UniqueConstraint("repo_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id"))
    number: Mapped[int]
    url: Mapped[str] = mapped_column(String(500))
    title: Mapped[str] = mapped_column(String(1000), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    author: Mapped[str] = mapped_column(String(100), default="")
    state: Mapped[str] = mapped_column(String(16), default="open")
    draft: Mapped[bool] = mapped_column(default=False)
    base_ref: Mapped[str] = mapped_column(String(500), default="")
    head_ref: Mapped[str] = mapped_column(String(500), default="")
    head_sha: Mapped[str | None] = mapped_column(String(64))
    base_sha: Mapped[str | None] = mapped_column(String(64))
    last_reviewed_sha: Mapped[str | None] = mapped_column(String(64))
    additions: Mapped[int] = mapped_column(default=0)
    deletions: Mapped[int] = mapped_column(default=0)
    changed_files: Mapped[int] = mapped_column(default=0)
    ci_status: Mapped[str | None] = mapped_column(String(32))
    my_status: Mapped[MyStatus] = mapped_column(_enum(MyStatus), default=MyStatus.NEW)
    priority: Mapped[Priority] = mapped_column(
        _enum(Priority), default=Priority.NORMAL, server_default=Priority.NORMAL.value
    )
    # The day you mean to have reviewed it by; the PR stays listed either way.
    due_on: Mapped[date | None]
    # Your tags, normalised (assay.tags): ["frontend", "back merge"].
    tags: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    risk_score: Mapped[float | None]
    severity_counts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    verdict: Mapped[Verdict | None] = mapped_column(_enum(Verdict))
    # Draft summary for the next posted review; written by "generate review", edited by the user.
    review_body: Mapped[str] = mapped_column(Text, default="")
    # Agents the user added to or removed from this PR's analyses: {"add": [...], "remove": [...]}.
    agent_overrides: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    # What you asked the reviewers to focus on for this PR, typed with its link. Trusted text:
    # it goes into the reviewers' prompts with the repository instructions.
    review_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Change tracking (assay.updates). `head_sha` above is the head the last ingest read; the
    # poller records the head GitHub reports now, and what changed since that ingest.
    remote_head_sha: Mapped[str | None] = mapped_column(String(64))
    checked_at: Mapped[datetime | None]
    check_error: Mapped[str | None] = mapped_column(Text)
    # None when nothing changed; see updates.UpdateInfo for the shape.
    update_info: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # When automatic intake added the PR because your review was requested (assay.intake).
    intake_at: Mapped[datetime | None]
    # The follow-up review's progress (assay.follow_up.replies): {"status", "requested_at",
    # "finished_at", "checked", "error", "cost_usd"}; None before the first one.
    follow_up: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    repo: Mapped[Repo] = relationship(back_populates="pull_requests")
    snapshots: Mapped[list[PrSnapshot]] = relationship(
        back_populates="pull_request", order_by="PrSnapshot.id"
    )
    threads: Mapped[list[PrThread]] = relationship(order_by="PrThread.github_id")


class PrSnapshot(Base):
    """One analysed head SHA. A local ref in the mirror pins the commits (see git.mirror)."""

    __tablename__ = "pr_snapshots"
    # Head and merge base together: a PR retargeted to another base keeps its head but gets a
    # different diff, and drafts anchored to the old diff must not move onto the new one.
    __table_args__ = (UniqueConstraint("pr_id", "head_sha", "merge_base_sha"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    head_sha: Mapped[str] = mapped_column(String(64))
    base_sha: Mapped[str] = mapped_column(String(64))
    merge_base_sha: Mapped[str] = mapped_column(String(64))
    # Parsed diff (see git.diff_parse.DiffFile.to_json); the viewer and the anchor checks use it.
    files: Mapped[list[Any]] = mapped_column(default=list)
    signals: Mapped[dict[str, Any]] = mapped_column(default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    pull_request: Mapped[PullRequest] = relationship(back_populates="snapshots")


class PrThread(Base):
    """A review comment on the PR, yours or anyone's.

    Never sent to Claude, except in the follow-up review you start: the replies to your own
    posted comments go with that comment to the reply check (assay.follow_up.replies).
    """

    __tablename__ = "pr_threads"
    __table_args__ = (UniqueConstraint("pr_id", "github_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    github_id: Mapped[int] = mapped_column(Integer)
    in_reply_to_id: Mapped[int | None]
    author: Mapped[str] = mapped_column(String(100))
    path: Mapped[str] = mapped_column(String(1000))
    side: Mapped[Side | None] = mapped_column(_enum(Side))
    line: Mapped[int | None]
    start_line: Mapped[int | None]
    original_line: Mapped[int | None]
    commit_id: Mapped[str] = mapped_column(String(64), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    html_url: Mapped[str] = mapped_column(String(500), default="")
    resolved: Mapped[bool | None]
    created_at_github: Mapped[datetime | None]
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"
    __table_args__ = (
        Index("ix_analysis_runs_pr", "pr_id", "status", "id"),
        Index(
            "uq_analysis_runs_one_active",
            "pr_id",
            unique=True,
            sqlite_where=text("status IN ('queued', 'running', 'waiting', 'paused')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("pr_snapshots.id"))
    kind: Mapped[str] = mapped_column(String(32), default="assessment")
    status: Mapped[RunStatus] = mapped_column(_enum(RunStatus), default=RunStatus.QUEUED)
    # Last stage that finished; a resumed run continues after it.
    stage: Mapped[str] = mapped_column(String(32), default="")
    error: Mapped[str | None] = mapped_column(Text)
    verdict: Mapped[Verdict | None] = mapped_column(_enum(Verdict))
    verdict_reason: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]

    agent_runs: Mapped[list[AgentRun]] = relationship(
        order_by="AgentRun.id", foreign_keys="AgentRun.run_id"
    )
    findings: Mapped[list[Finding]] = relationship(order_by="Finding.id")


class Agent(Base):
    """A specialist reviewer in the registry (PLAN.md section 4, "Default agents").

    Built-in agents are seeded from code (review.agents); their prompt lives in versions.
    """

    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("user_id", "slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    # Shown to triage: when this agent is worth running.
    when_relevant: Mapped[str] = mapped_column(Text, default="")
    categories: Mapped[list[Any]] = mapped_column(default=list)
    always_run: Mapped[bool] = mapped_column(default=False)
    # Rules that force the agent on (see review.agents.rule_reason).
    rules: Mapped[list[Any]] = mapped_column(default=list)
    # Extra context beyond the shared pack, such as "database_schema".
    extra_context: Mapped[list[Any]] = mapped_column(default=list)
    enabled: Mapped[bool] = mapped_column(default=True)
    built_in: Mapped[bool] = mapped_column(default=True)
    model_override: Mapped[str | None] = mapped_column(String(64))
    current_version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    versions: Mapped[list[AgentVersion]] = relationship(order_by="AgentVersion.version")


class AgentVersion(Base):
    """One saved prompt. Editing creates a new version; findings record the one that ran."""

    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id"))
    version: Mapped[int]
    prompt: Mapped[str] = mapped_column(Text)
    # Where the text came from: the shipped default, the user's edit, or a reset to default.
    origin: Mapped[str] = mapped_column(String(16), default="default")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AgentTrial(Base):
    """An agent run with an unsaved prompt on a PR already assessed, compared with that run."""

    __tablename__ = "agent_trials"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    agent_slug: Mapped[str] = mapped_column(String(64))
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    # The finished assessment the trial is compared with.
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"))
    prompt: Mapped[str] = mapped_column(Text)
    # queued, running, done or failed
    status: Mapped[str] = mapped_column(String(16), default="queued")
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any]] = mapped_column(default=dict)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]


class AgentRun(Base):
    """Separates "checked and clean" from "not checked"."""

    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_run", "run_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"))
    agent_slug: Mapped[str] = mapped_column(String(64))
    agent_version: Mapped[int] = mapped_column(default=1)
    required: Mapped[bool] = mapped_column(default=True)
    status: Mapped[AgentRunStatus] = mapped_column(_enum(AgentRunStatus))
    selection_reason: Mapped[str] = mapped_column(Text, default="")
    selected_by: Mapped[str] = mapped_column(String(16), default="rule")
    categories: Mapped[list[Any]] = mapped_column(default=list)
    # Headings the agent reported assessing; None when it does not report them.
    categories_checked: Mapped[list[Any] | None] = mapped_column(JSON)
    files_examined: Mapped[list[Any]] = mapped_column(default=list)
    files_skipped: Mapped[list[Any]] = mapped_column(default=list)
    # Re-analysis after new commits: the earlier run whose results for unchanged files were
    # kept, and those files. Files examined includes them; this says they were not re-read.
    carried_from_run_id: Mapped[int | None] = mapped_column(ForeignKey("analysis_runs.id"))
    files_carried: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    error: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Set while the run is live, so the PR page can show what each agent is doing.
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    # The latest steps, oldest first: [{"at": iso time, "text": one line}].
    activity: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    # A large PR reviewed in groups (pipeline.grouping): {"key": the run config's groups key,
    # "total": groups, "done": {group index: its result}}. Kept across a resume, so a resumed
    # run reviews only the groups this agent had not finished; {} for a PR in one pack.
    group_results: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")


class Explanation(Base):
    """What the PR is for, how it works, and the order to read it in (feature 4)."""

    __tablename__ = "explanations"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"), unique=True)
    why: Mapped[str] = mapped_column(Text, default="")
    how: Mapped[str] = mapped_column(Text, default="")
    # [{"path": ..., "summary": ...}] in reading order; only files in the diff.
    walkthrough: Mapped[list[Any]] = mapped_column(default=list)
    # Does it do what it says: {"claims": [{claim, status, where}], "beyond": [str]}.
    intent: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Conversation(Base):
    """A chat about one PR (feature 7). It reads the code of one snapshot."""

    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_pr", "pr_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("pr_snapshots.id"))
    # The last turn's failure, shown in the panel; cleared by the next question.
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    messages: Mapped[list[ChatMessage]] = relationship(order_by="ChatMessage.id")


class ChatMessage(Base):
    """One API message, stored exactly as sent or received so history replays unchanged.

    Assistant content keeps thinking blocks and tool calls; a user message either holds the
    question or the results of the tools the assistant asked for.
    """

    __tablename__ = "chat_messages"
    __table_args__ = (Index("ix_chat_messages_conversation", "conversation_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[list[Any]] = mapped_column(default=list)
    # For a question: the lines it is about ({"path", "side", "start_line", "end_line"}).
    context: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class FileView(Base):
    """A file the user marked viewed, by content: it stops counting once the file changes."""

    __tablename__ = "file_views"
    __table_args__ = (UniqueConstraint("pr_id", "path", "blob_sha"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    path: Mapped[str] = mapped_column(String(1000))
    blob_sha: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class KnowledgeNote(Base):
    """A business rule or fact the code does not state, written by the user.

    repo_id None means the whole workspace. Notes go into every review and chat for their scope.
    """

    __tablename__ = "knowledge_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    repo_id: Mapped[int | None] = mapped_column(ForeignKey("repos.id"))
    text: Mapped[str] = mapped_column(Text)
    # "written" by hand, or "chat" when saved from an answer with "Remember this".
    origin: Mapped[str] = mapped_column(String(16), default="written")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class PrGroup(Base):
    """A change set: related PRs across repositories, or a PR stacked on another PR's branch."""

    __tablename__ = "pr_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    name: Mapped[str] = mapped_column(String(200), default="")
    # "cross-service" or "stacked"
    relation: Mapped[str] = mapped_column(String(32), default="cross-service")
    # "suggested" when confirmed from a suggestion, "manual" otherwise
    formed_by: Mapped[str] = mapped_column(String(16), default="manual")
    # What you asked the reviewers to focus on across the feature; trusted, like review_note.
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    # The feature overview written by the model once every PR is analysed (assay.features):
    # {"basis": [run ids], "summary", "order", "flow", "risks", "error", "written_at"}.
    overview: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    members: Mapped[list[PrGroupMember]] = relationship(
        order_by="PrGroupMember.id", cascade="all, delete-orphan"
    )


class PrGroupMember(Base):
    __tablename__ = "pr_group_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("pr_groups.id"))
    # A PR is in at most one group.
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"), unique=True)


class ServiceLink(Base):
    """The service map: "from_repo reaches to_repo through `hint`" (a URL setting, a topic...)."""

    __tablename__ = "service_links"
    __table_args__ = (UniqueConstraint("from_repo_id", "to_repo_id", "hint"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    from_repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id"))
    to_repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id"))
    # "http", "queue" or "library"
    kind: Mapped[str] = mapped_column(String(16), default="http")
    hint: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class RawFinding(Base):
    """An agent's output before anchoring, kept for audit."""

    __tablename__ = "raw_findings"
    __table_args__ = (Index("ix_raw_findings_agent_run", "agent_run_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id"))
    payload: Mapped[dict[str, Any]]


class Finding(Base):
    __tablename__ = "findings"
    __table_args__ = (Index("ix_findings_pr_state", "pr_id", "state"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"))
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    category: Mapped[str] = mapped_column(String(64))
    severity: Mapped[Severity] = mapped_column(_enum(Severity))
    confidence_tier: Mapped[ConfidenceTier] = mapped_column(_enum(ConfidenceTier))
    confidence_basis: Mapped[str] = mapped_column(Text, default="")
    title: Mapped[str] = mapped_column(String(500))
    why_it_matters: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    path: Mapped[str | None] = mapped_column(String(1000))
    side: Mapped[Side | None] = mapped_column(_enum(Side))
    start_line: Mapped[int | None]
    end_line: Mapped[int | None]
    head_sha: Mapped[str] = mapped_column(String(64))
    in_diff: Mapped[bool] = mapped_column(default=False)
    anchor_status: Mapped[AnchorStatus] = mapped_column(_enum(AnchorStatus))
    evidence: Mapped[list[Any]] = mapped_column(default=list)
    assumptions: Mapped[list[Any]] = mapped_column(default=list)
    suggested_fix: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    sources: Mapped[list[Any]] = mapped_column(default=list)
    verification: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # A contract finding's other side, in a linked PR: {"repo", "pr_id", "number", "path",
    # "start_line", "end_line", "quote", "anchored", "fix_in"}. None for every other finding.
    related: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    fingerprint: Mapped[str] = mapped_column(String(64))
    # Every fingerprint folded into this finding by merging, its own first. A later run's
    # finding is the same one when any of these match (pipeline.tracking).
    fingerprints: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    state: Mapped[FindingState] = mapped_column(_enum(FindingState), default=FindingState.OPEN)
    # You picked it for your review while reading it: its draft is written included, even where
    # the repository's strictness would leave it out (pipeline.drafts). Kept across re-analyses.
    shortlisted: Mapped[bool] = mapped_column(default=False, server_default="0")
    # Why you dismissed it, when you said: "wrong", "not_worth_raising", "duplicate", "style".
    # The cheapest signal of what to flag less; empty when open or not given.
    dismiss_reason: Mapped[str] = mapped_column(String(32), default="", server_default="")
    # Re-analysis only: new, still_open or fixed, compared with the run it built on, and why.
    change: Mapped[str | None] = mapped_column(String(16))
    change_reason: Mapped[str | None] = mapped_column(Text)
    previous_finding_id: Mapped[int | None] = mapped_column(ForeignKey("findings.id"))
    # The dismissal rule that matched it: it hid the finding, or would have, had the finding
    # not been confirmed high or critical (assay.rules).
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("dismissal_rules.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    rule: Mapped[DismissalRule | None] = relationship()


class Diagram(Base):
    """The flow a run's PR changes, as a validated graph (pipeline.diagram, PLAN.md section 5)."""

    __tablename__ = "diagrams"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_runs.id"), unique=True)
    applicable: Mapped[bool] = mapped_column(default=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    # {"nodes": [...], "edges": [...], "dropped": {...}} after validation.
    graph: Mapped[dict[str, Any]] = mapped_column(default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ProbeTarget(Base):
    """A function in a PR that you probe (assay.probe, PLAN.md section 6)."""

    __tablename__ = "probe_targets"
    __table_args__ = (UniqueConstraint("pr_id", "path", "qualname"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    path: Mapped[str] = mapped_column(String(1000))
    # "name", or "Class.method".
    qualname: Mapped[str] = mapped_column(String(300))
    language: Mapped[str] = mapped_column(String(32))
    # Stubs a new probe starts with: proposed by the model, kept as you edit them.
    stubs: Mapped[list[Any]] = mapped_column(default=list)
    # The model's notes on the function's outside boundaries.
    notes: Mapped[str] = mapped_column(Text, default="")
    # Callers in other readable repositories, found when suggesting.
    callers: Mapped[list[Any]] = mapped_column(default=list)
    # Suggesting cases: none, working, done or failed.
    suggest_state: Mapped[str] = mapped_column(String(16), default="none")
    suggest_error: Mapped[str | None] = mapped_column(Text)
    # Why the words you typed last could not be turned into a call.
    typed_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    probes: Mapped[list[Probe]] = relationship(
        back_populates="target", order_by="Probe.id", cascade="all, delete-orphan"
    )


class Probe(Base):
    """One call to make: arguments, stubs and what you expect."""

    __tablename__ = "probes"

    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("probe_targets.id"))
    label: Mapped[str] = mapped_column(String(300), default="")
    args: Mapped[list[Any]] = mapped_column(default=list)
    kwargs: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # How to build the instance for a method ({"$expr": ...}); None for the default.
    receiver: Mapped[Any | None] = mapped_column(JSON)
    stubs: Mapped[list[Any]] = mapped_column(default=list)
    # {"kind": "any" | "returns" | "raises", ...} (probe.protocol.check_expect).
    expect: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # manual, typed (from your words) or suggested (by the model).
    origin: Mapped[str] = mapped_column(String(16), default="manual")
    # Why the model suggested it, or the words it was typed from.
    note: Mapped[str] = mapped_column(Text, default="")
    trace: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    target: Mapped[ProbeTarget] = relationship(back_populates="probes")
    runs: Mapped[list[ProbeRun]] = relationship(
        back_populates="probe", order_by="ProbeRun.id", cascade="all, delete-orphan"
    )


class ProbeRun(Base):
    """A probe run in the sandbox at one commit, and what came back."""

    __tablename__ = "probe_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    probe_id: Mapped[int] = mapped_column(ForeignKey("probes.id"))
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("pr_snapshots.id"))
    head_sha: Mapped[str] = mapped_column(String(64))
    # queued, running, done or failed (failed: the sandbox could not run it at all).
    status: Mapped[str] = mapped_column(String(16), default="queued")
    # The protocol's result (probe.protocol.read_result); trace included.
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # pass, fail, or None when nothing was expected.
    verdict: Mapped[str | None] = mapped_column(String(8))
    reasons: Mapped[list[Any]] = mapped_column(default=list)
    # A copy of what was asked for, so the result can be read after the probe changes.
    request: Mapped[dict[str, Any]] = mapped_column(default=dict)
    environment: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str | None] = mapped_column(Text)
    log: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]

    probe: Mapped[Probe] = relationship(back_populates="runs")


class DismissalRule(Base):
    """A "don't raise this kind of thing here again" rule (assay.rules).

    A rule covers one repository, or all of them when repo_id is empty, and narrows by any of
    category, a path pattern and text in the finding; at least one of the three is set.
    """

    __tablename__ = "dismissal_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(default=LOCAL_USER_ID)
    repo_id: Mapped[int | None] = mapped_column(ForeignKey("repos.id"))
    category: Mapped[str | None] = mapped_column(String(64))
    # fnmatch pattern on the finding's path, such as "legacy/*" or "*.sql".
    path_glob: Mapped[str | None] = mapped_column(String(500))
    # Case-insensitive text looked for in the title, why it matters and detail.
    pattern: Mapped[str | None] = mapped_column(String(500))
    reason: Mapped[str] = mapped_column(Text, default="")
    example_title: Mapped[str] = mapped_column(String(500), default="")
    enabled: Mapped[bool] = mapped_column(default=True)
    hits: Mapped[int] = mapped_column(default=0)
    last_hit_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    repo: Mapped[Repo | None] = relationship()


class DraftComment(Base):
    __tablename__ = "draft_comments"
    __table_args__ = (Index("ix_draft_comments_pr", "pr_id", "snapshot_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("pr_snapshots.id"))
    source_finding_id: Mapped[int | None] = mapped_column(ForeignKey("findings.id"))
    origin: Mapped[DraftOrigin] = mapped_column(_enum(DraftOrigin))
    path: Mapped[str | None] = mapped_column(String(1000))
    side: Mapped[Side | None] = mapped_column(_enum(Side))
    start_line: Mapped[int | None]
    end_line: Mapped[int | None]
    generated_body: Mapped[str] = mapped_column(Text, default="")
    current_body: Mapped[str] = mapped_column(Text, default="")
    suggestion_code: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[Severity | None] = mapped_column(_enum(Severity))
    category: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[DraftState] = mapped_column(_enum(DraftState), default=DraftState.DRAFT)
    # Why an outdated draft can no longer be posted (pipeline.draft_carry).
    outdated_reason: Mapped[str | None] = mapped_column(Text)
    profile_version: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class PostedReview(Base):
    __tablename__ = "posted_reviews"
    __table_args__ = (Index("ix_posted_reviews_pr", "pr_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    head_sha: Mapped[str] = mapped_column(String(64))
    event: Mapped[ReviewEvent] = mapped_column(_enum(ReviewEvent))
    body: Mapped[str] = mapped_column(Text, default="")
    github_review_id: Mapped[int]
    html_url: Mapped[str] = mapped_column(String(500), default="")
    posted_at: Mapped[datetime] = mapped_column(default=utcnow)

    comments: Mapped[list[PostedComment]] = relationship(order_by="PostedComment.id")


class PostedComment(Base):
    __tablename__ = "posted_comments"
    __table_args__ = (Index("ix_posted_comments_review", "posted_review_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    posted_review_id: Mapped[int] = mapped_column(ForeignKey("posted_reviews.id"))
    draft_id: Mapped[int | None] = mapped_column(ForeignKey("draft_comments.id"))
    github_comment_id: Mapped[int | None]
    html_url: Mapped[str] = mapped_column(String(500), default="")
    path: Mapped[str] = mapped_column(String(1000))
    side: Mapped[Side] = mapped_column(_enum(Side))
    line: Mapped[int]
    start_line: Mapped[int | None]
    body: Mapped[str] = mapped_column(Text)
    outdated: Mapped[bool] = mapped_column(default=False)
    # Outcome signals (assay.outcomes): the thread's state on GitHub, whether the commented
    # lines changed after posting, and how many replies the comment has.
    thread_resolved: Mapped[bool | None]
    anchored_lines_changed: Mapped[bool | None]
    replies: Mapped[int] = mapped_column(default=0, server_default="0")
    outcome_checked_at: Mapped[datetime | None]
    # Your decision in the follow-up (assay.follow_up): "reply_accepted" when the author's
    # answer convinced you, "dropped" when you let the comment go. None while it stands.
    settled: Mapped[str | None] = mapped_column(String(32))
    settled_at: Mapped[datetime | None]
    # The model's reading of the author's replies (assay.follow_up.replies): {"verdict",
    # "reason", "suggested_reply", "reply_id", "head_sha", "checked_at"}.
    reply_check: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    replies_drafted: Mapped[list[CommentReply]] = relationship(order_by="CommentReply.id")


class CommentReply(Base):
    """Your answer in the thread of a comment you posted, sent with your next post."""

    __tablename__ = "comment_replies"
    __table_args__ = (Index("ix_comment_replies_comment", "posted_comment_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    posted_comment_id: Mapped[int] = mapped_column(ForeignKey("posted_comments.id"))
    body: Mapped[str] = mapped_column(Text, default="")
    # selected (goes with the next post), posted or discarded.
    state: Mapped[str] = mapped_column(String(16), default="selected")
    github_comment_id: Mapped[int | None]
    html_url: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    posted_at: Mapped[datetime | None]


class ReviewPoints(Base):
    """Points you typed for the model to check against a finished analysis (assay.follow_up)."""

    __tablename__ = "review_points"

    id: Mapped[int] = mapped_column(primary_key=True)
    pr_id: Mapped[int] = mapped_column(ForeignKey("pull_requests.id"))
    # The finished analysis the points were checked against; its findings gain the results.
    run_id: Mapped[int | None] = mapped_column(ForeignKey("analysis_runs.id"))
    text: Mapped[str] = mapped_column(Text)
    # queued, running, done or failed
    status: Mapped[str] = mapped_column(String(16), default="queued")
    # One per point: {"point", "text", "verdict", "reason", "finding_id"}.
    results: Mapped[list[Any]] = mapped_column(default=list)
    error: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]


class LlmCall(Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_run", "run_id"),
        Index("ix_llm_calls_agent_run", "agent_run_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("analysis_runs.id"))
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id"))
    purpose: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cache_read_tokens: Mapped[int] = mapped_column(default=0)
    cache_write_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    duration_ms: Mapped[int] = mapped_column(default=0)
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    request_id: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(Text)
    # Where the call went: "api" (billed to the Anthropic key) or "claude_code" (the user's own
    # Claude Code; cost is Claude Code's estimate of plan usage, not a bill).
    source: Mapped[str] = mapped_column(String(16), default="api", server_default="api")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AppSetting(Base):
    """A setting the user changes in the app, such as the spending cap."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(default=dict)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Job(Base):
    """The persistent queue."""

    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status", "status", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus), default=JobStatus.QUEUED)
    attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    # Not taken before this time: a paused analysis waits for the usage limit to reset.
    not_before: Mapped[datetime | None]
