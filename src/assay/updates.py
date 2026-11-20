"""Detecting new commits on PRs already analysed (Phase 4, change tracking).

A check reads each open PR from GitHub with a conditional request, so a PR that has not changed
costs nothing against the rate limit. When the head moved, it fetches the new commits and works
out what kind of change it was, compared with the snapshot of the last finished analysis:

- new_commits: the old head is an ancestor of the new one (a plain push);
- force_push: history was rewritten (a rebase, an amend, a squash); `git range-diff` pairs the
  old commits with the new ones;
- retargeted: the PR now merges into another branch.

It also lists the files whose change in the PR is different now, comparing the PR's own diff
before and after rather than the two heads, so commits pulled in from the base are not counted.
Nothing here calls a model; re-analysis is the user's choice.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from assay.app_settings import updates_settings
from assay.db.engine import session_scope
from assay.db.models import Job, JobStatus, MyStatus, PrSnapshot, PullRequest
from assay.db.types import utcnow
from assay.git.mirror import MirrorError
from assay.git.runner import GitError
from assay.github.reader import GitHubReader, PullInfo
from assay.github.rest import GitHubError
from assay.github.urls import PrRef
from assay.outcomes import has_posted_comments, refresh
from assay.pipeline.common import latest_run, mirror_seed
from assay.services import Services

log = logging.getLogger(__name__)

CHECK_JOB: Final = "check_updates"
MAX_COMMITS: Final = 50
MAX_FILES: Final = 200
MAX_RANGE_DIFF_CHARS: Final = 40_000


class UpdateError(Exception):
    pass


@dataclass(frozen=True)
class Baseline:
    """What the last finished analysis looked at."""

    head_sha: str
    merge_base_sha: str
    base_ref: str
    files: list[dict[str, Any]]


# --- comparing two versions of a PR ---------------------------------------------------------


def _file_key(data: dict[str, Any]) -> str:
    return str(data.get("new_path") or data.get("old_path") or "")


def _signature(data: dict[str, Any]) -> tuple[Any, ...]:
    """What a file's change in the PR is, ignoring line numbers and surrounding context.

    Context lines and positions move whenever the base moves; the added and removed lines are
    the PR's own change. A binary file has no lines, so its new blob stands in for them.
    """
    changed = tuple(
        (line[0], line[1])
        for hunk in data.get("hunks", [])
        for line in hunk.get("lines", [])
        if line[0] != "context"
    )
    return (
        data.get("status"),
        data.get("old_path"),
        data.get("new_path"),
        data.get("old_mode"),
        data.get("new_mode"),
        data.get("new_blob") if data.get("binary") else None,
        changed,
    )


def changed_paths(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[str]:
    """Files whose change in the PR differs between two diffs, in the new diff's order."""
    before = {_file_key(f): _signature(f) for f in old}
    after = {_file_key(f): _signature(f) for f in new}
    paths = [key for key in after if before.get(key) != after[key]]
    paths += [key for key in before if key not in after]
    return paths


# --- one PR ---------------------------------------------------------------------------------


def baseline_for(session: Session, pr_id: int) -> Baseline | None:
    run = latest_run(session, pr_id, done_only=True)
    if run is None or run.snapshot_id is None:
        return None
    snapshot = session.get(PrSnapshot, run.snapshot_id)
    pr = session.get(PullRequest, pr_id)
    if snapshot is None or pr is None:  # pragma: no cover - foreign keys
        return None
    return Baseline(snapshot.head_sha, snapshot.merge_base_sha, pr.base_ref, list(snapshot.files))


def check_pr(services: Services, pr_id: int) -> str:
    """Compare a PR on GitHub with its last analysis. Returns what happened, for logs and tests.

    unchanged, updated (the stored change was written or cleared), or not_analysed.
    """
    with session_scope(services.sessions) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None:
            raise UpdateError(f"pull request {pr_id} not found")
        repo = pr.repo
        ref = PrRef(repo.owner, repo.name, pr.number)
        remote_url, seed = repo.remote_url, mirror_seed(repo)
        baseline = baseline_for(session, pr_id)
        known = dict(pr.update_info) if pr.update_info else None
        state_before = (pr.state, pr.title, pr.draft)

    with services.github(ref.owner) as rest:
        info = GitHubReader(rest).pull(ref)

    info_changed = (info.state, info.title, info.draft) != state_before
    if baseline is None:
        _save(services, pr_id, info, None, keep_info=False, changed=info_changed)
        return "updated" if info_changed else "not_analysed"

    same_place = info.head_sha == baseline.head_sha and info.base_ref == baseline.base_ref
    if same_place:
        _save(services, pr_id, info, None, keep_info=False, changed=info_changed or bool(known))
        return "updated" if info_changed or known else "unchanged"

    already_known = (
        known is not None
        and known.get("from_head") == baseline.head_sha
        and known.get("to_head") == info.head_sha
        and known.get("to_base_ref") == info.base_ref
    )
    if already_known:
        _save(services, pr_id, info, None, keep_info=True, changed=info_changed)
        return "updated" if info_changed else "unchanged"

    change = describe_change(services, ref, remote_url, seed, baseline, info)
    _save(services, pr_id, info, change, keep_info=False, changed=True)
    return "updated"


def refresh_outcomes(services: Services, pr_id: int) -> None:
    """What happened to the PR's posted comments. Never fails the check it rides on."""
    if not has_posted_comments(services, pr_id):
        return
    try:
        refresh(services, pr_id)
    except (GitHubError, GitError, MirrorError) as exc:
        log.warning("outcomes of PR %s could not be read: %s", pr_id, exc)


def describe_change(
    services: Services,
    ref: PrRef,
    remote_url: str,
    seed: Path | None,
    baseline: Baseline,
    info: PullInfo,
) -> dict[str, Any]:
    mirror = services.mirror(ref.owner, ref.repo, remote_url, network=True)
    mirror.ensure(seed_from=seed)
    mirror.fetch_pull(ref.number, info.base_ref)
    for sha in (info.head_sha, info.base_sha, baseline.head_sha, baseline.merge_base_sha):
        if not mirror.has_commit(sha):
            raise UpdateError(f"commit {sha[:12]} not found after fetching")
    merge_base = mirror.merge_base(info.base_sha, info.head_sha)
    new_files = [f.to_json() for f in mirror.diff(merge_base, info.head_sha)]
    paths = changed_paths(baseline.files, new_files)

    if info.base_ref != baseline.base_ref:
        kind = "retargeted"
    elif mirror.is_ancestor(baseline.head_sha, info.head_sha):
        kind = "new_commits"
    else:
        kind = "force_push"

    since = baseline.head_sha if kind == "new_commits" else merge_base
    commits = mirror.commits(since, info.head_sha, limit=MAX_COMMITS + 1)
    range_diff: dict[str, Any] | None = None
    if kind == "force_push":
        result = mirror.range_diff(
            baseline.merge_base_sha, baseline.head_sha, merge_base, info.head_sha
        )
        range_diff = {
            "counts": result.counts,
            "pairs": [list(pair) for pair in result.pairs[:MAX_COMMITS]],
            "text": result.text[:MAX_RANGE_DIFF_CHARS],
            "truncated": len(result.text) > MAX_RANGE_DIFF_CHARS,
        }
    return {
        "kind": kind,
        "from_head": baseline.head_sha,
        "to_head": info.head_sha,
        "from_base_ref": baseline.base_ref,
        "to_base_ref": info.base_ref,
        "base_moved": merge_base != baseline.merge_base_sha,
        "commits": [
            {"sha": c.sha, "author": c.author, "subject": c.subject} for c in commits[:MAX_COMMITS]
        ],
        "commit_count_capped": len(commits) > MAX_COMMITS,
        "files": paths[:MAX_FILES],
        "file_count": len(paths),
        "range_diff": range_diff,
        "detected_at": utcnow().isoformat(),
    }


def _save(
    services: Services,
    pr_id: int,
    info: PullInfo,
    change: dict[str, Any] | None,
    *,
    keep_info: bool,
    changed: bool,
) -> None:
    values: dict[str, Any] = {
        "state": info.state,
        "title": info.title,
        "draft": info.draft,
        "remote_head_sha": info.head_sha,
        "checked_at": utcnow(),
        "check_error": None,
    }
    if not keep_info:
        values["update_info"] = change
    if not changed:
        # A check that found nothing new must not reorder the dashboard.
        values["updated_at"] = PullRequest.updated_at
    with session_scope(services.sessions) as session:
        session.execute(update(PullRequest).where(PullRequest.id == pr_id).values(**values))
    if changed:
        services.events.bump()


def record_error(services: Services, pr_id: int, error: str) -> None:
    with session_scope(services.sessions) as session:
        session.execute(
            update(PullRequest)
            .where(PullRequest.id == pr_id)
            .values(
                checked_at=utcnow(), check_error=error[:2000], updated_at=PullRequest.updated_at
            )
        )
    services.events.bump()


# --- many PRs, as a job ---------------------------------------------------------------------


def prs_to_check(session: Session) -> list[int]:
    """Open PRs you have not set aside."""
    return list(
        session.scalars(
            select(PullRequest.id)
            .where(PullRequest.state == "open", PullRequest.my_status != MyStatus.IGNORED)
            .order_by(PullRequest.id)
        )
    )


def check_updates(services: Services, pr_ids: list[int] | None = None) -> dict[str, int]:
    """Check the given PRs, or every open one. One PR failing does not stop the others."""
    if pr_ids is None:
        with session_scope(services.sessions) as session:
            pr_ids = prs_to_check(session)
    outcomes: dict[str, int] = {}
    for pr_id in pr_ids:
        try:
            outcome = check_pr(services, pr_id)
            refresh_outcomes(services, pr_id)
        except (GitHubError, GitError, MirrorError, UpdateError) as exc:
            log.warning("checking PR %s for new commits failed: %s", pr_id, exc)
            record_error(services, pr_id, str(exc))
            outcome = "failed"
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    return outcomes


def queue_check(session: Session, pr_ids: list[int] | None = None) -> Job:
    """Queue a check, unless the same one is already waiting to run."""
    payload: dict[str, Any] = {} if pr_ids is None else {"pr_ids": sorted(pr_ids)}
    for job in session.scalars(
        select(Job).where(Job.type == CHECK_JOB, Job.status == JobStatus.QUEUED)
    ):
        waiting = job.payload.get("pr_ids")
        if waiting is None or waiting == payload.get("pr_ids"):
            return job
    job = Job(type=CHECK_JOB, payload=payload)
    session.add(job)
    session.flush()
    return job


def run_check_job(services: Services, payload: dict[str, Any]) -> None:
    ids = payload.get("pr_ids")
    check_updates(services, [int(i) for i in ids] if isinstance(ids, list) else None)


class UpdatePoller:
    """Queues a check of every open PR at the interval set in the app (0 turns it off).

    It wakes every `tick_seconds` to read the setting, so a change applies without a restart.
    The first check runs as soon as the server starts.
    """

    def __init__(
        self,
        services: Services,
        notify: Callable[[], None],
        *,
        tick_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._services = services
        self._notify = notify
        self._tick = tick_seconds
        self._clock = clock
        self._last: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="assay-update-poller", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def tick(self) -> bool:
        """Queue a check if one is due. Returns whether it did."""
        with session_scope(self._services.sessions) as session:
            minutes = updates_settings(session).poll_minutes
            if minutes <= 0:
                return False
            now = self._clock()
            if self._last is not None and now - self._last < minutes * 60:
                return False
            queue_check(session)
            self._last = now
        self._notify()
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # the poller must outlive a bad tick (a locked database, say)
                log.exception("update poller tick failed")
            self._stop.wait(self._tick)
