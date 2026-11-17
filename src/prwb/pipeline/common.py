"""Helpers shared by the pipeline stages."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from prwb.analysis.context_pack import ContextPack, PrDescription, build_context_pack
from prwb.db.models import PrSnapshot, PullRequest, Repo
from prwb.git.diff_parse import DiffFile, DiffSide
from prwb.git.mirror import Mirror
from prwb.github.urls import PrRef
from prwb.review.anchor import split_lines
from prwb.services import Services


class PipelineError(Exception):
    pass


@dataclass(frozen=True)
class SnapshotView:
    """A detached copy of what a stage needs, so no session stays open during network calls."""

    pr_id: int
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
        repo_owner=repo.owner,
        repo_name=repo.name,
        remote_url=repo.remote_url,
        instructions=repo.instructions,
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
    )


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
            content = self._mirror.read_file(sha, path)
            self._cache[key] = split_lines(content) if content is not None else None
        return self._cache[key]


def context_pack_for(services: Services, view: SnapshotView) -> ContextPack:
    mirror = local_mirror(services, view)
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
        repo_instructions=view.instructions,
        max_chars=services.settings.max_context_chars,
    )


def mirror_seed(repo: Repo) -> Path | None:
    return Path(repo.local_clone_path) if repo.local_clone_path else None
