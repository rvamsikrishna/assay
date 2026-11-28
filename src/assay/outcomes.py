"""What happened to the comments you posted (Phase 4, step 4; used by Phase 5's stats).

For each posted comment, two signals, recorded and shown, not yet acted on:

- its thread: resolved or not, outdated on GitHub or not, and how many replies it has, read
  with one GraphQL query per PR (reviewThreads; a read with the read-only token);
- whether the lines it was on changed after it was posted, from the diff between the head it
  was posted on and the PR's head now (the same line mapping drafts use, draft_carry). A
  comment whose lines then changed is the clearest sign it led to a change, though not proof.

The PR's review comments, the author's replies among them, are read again too (REST, with the
ETag cache), so replies show without a new analysis (assay.follow_up).

Refreshed by the check for new commits (updates.check_pr) for PRs with posted comments.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from assay.db.engine import session_scope
from assay.db.models import PostedComment, PostedReview, PrThread, PullRequest, Side
from assay.db.types import utcnow
from assay.git.diff_parse import DiffFile
from assay.git.line_map import map_range
from assay.git.mirror import MirrorError
from assay.git.runner import GitError
from assay.github.reader import GitHubReader, ReviewComment
from assay.github.rest import GitHubError, GitHubRest
from assay.github.urls import PrRef
from assay.services import Services

log = logging.getLogger(__name__)

MAX_THREAD_PAGES: Final = 10
_THREADS_QUERY: Final = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          isResolved
          isOutdated
          comments(first: 1) { totalCount nodes { databaseId } }
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class ThreadState:
    resolved: bool
    outdated: bool
    replies: int


def read_threads(rest: GitHubRest, ref: PrRef) -> dict[int, ThreadState] | None:
    """Each review thread's state, by the id of the comment that started it; None if unreadable."""
    threads: dict[int, ThreadState] = {}
    after: str | None = None
    for _page in range(MAX_THREAD_PAGES):
        variables = {"owner": ref.owner, "name": ref.repo, "number": ref.number, "after": after}
        try:
            reply = rest.request(
                "POST", "/graphql", json={"query": _THREADS_QUERY, "variables": variables}
            ).json()
            connection = reply["data"]["repository"]["pullRequest"]["reviewThreads"]
        except (GitHubError, ValueError, KeyError, TypeError):
            return None
        for node in connection.get("nodes") or []:
            comments = node.get("comments") or {}
            first = (comments.get("nodes") or [{}])[0]
            comment_id = first.get("databaseId") if isinstance(first, dict) else None
            if isinstance(comment_id, int):
                threads[comment_id] = ThreadState(
                    resolved=bool(node.get("isResolved")),
                    outdated=bool(node.get("isOutdated")),
                    replies=max(0, int(comments.get("totalCount") or 1) - 1),
                )
        page = connection.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        after = page.get("endCursor")
    return threads


@dataclass(frozen=True)
class _Posted:
    id: int
    github_id: int | None
    head_sha: str
    path: str
    side: Side
    start_line: int
    line: int
    lines_changed: bool | None


def refresh(services: Services, pr_id: int) -> dict[str, int]:
    """Read what happened to this PR's posted comments. Returns counts, for logs and tests."""
    with services.sessions() as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None:
            return {}
        repo = pr.repo
        ref = PrRef(repo.owner, repo.name, pr.number)
        remote_url = repo.remote_url
        head = pr.remote_head_sha or pr.head_sha
        posted = [
            _Posted(
                c.id,
                c.github_comment_id,
                review.head_sha,
                c.path,
                c.side,
                c.start_line or c.line,
                c.line,
                c.anchored_lines_changed,
            )
            for review in session.scalars(select(PostedReview).where(PostedReview.pr_id == pr_id))
            for c in review.comments
        ]
    if not posted:
        return {}

    with services.github(ref.owner) as rest:
        threads = read_threads(rest, ref)
        comments = GitHubReader(rest).review_comments(ref)
    changed = _lines_changed(services, ref, remote_url, head, posted)

    counts = {"resolved": 0, "lines_changed": 0, "replies": 0}
    with session_scope(services.sessions) as session:
        store_threads(session, pr_id, comments)
        for item in posted:
            comment = session.get(PostedComment, item.id)
            if comment is None:  # pragma: no cover - deleted meanwhile
                continue
            state = threads.get(item.github_id) if threads and item.github_id else None
            if state is not None:
                comment.thread_resolved = state.resolved
                comment.replies = state.replies
                comment.outdated = comment.outdated or state.outdated
            if item.id in changed:
                comment.anchored_lines_changed = changed[item.id]
                comment.outdated = comment.outdated or changed[item.id]
            comment.outcome_checked_at = utcnow()
            counts["resolved"] += bool(comment.thread_resolved)
            counts["lines_changed"] += bool(comment.anchored_lines_changed)
            counts["replies"] += comment.replies
    if threads is None:
        log.warning("review threads of %s could not be read", ref)
    return counts


def store_threads(session: Session, pr_id: int, comments: list[ReviewComment]) -> None:
    """Replace the PR's review comments with the ones just read from GitHub."""
    session.execute(delete(PrThread).where(PrThread.pr_id == pr_id))
    for comment in comments:
        session.add(
            PrThread(
                pr_id=pr_id,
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


def _lines_changed(
    services: Services, ref: PrRef, remote_url: str, head: str | None, posted: list[_Posted]
) -> dict[int, bool]:
    """For comments not yet known to be changed: did their lines change since they were posted?

    Only the right side is mapped: the base side moves only when the base does. Commits not in
    the local mirror are skipped; the next check after a fetch picks them up.
    """
    if head is None:
        return {}
    mirror = services.mirror(ref.owner, ref.repo, remote_url)
    diffs: dict[str, dict[str, DiffFile]] = {}
    result: dict[int, bool] = {}
    for item in posted:
        if item.lines_changed or item.side is Side.LEFT or item.head_sha == head:
            continue
        try:
            if item.head_sha not in diffs:
                if not (mirror.has_commit(item.head_sha) and mirror.has_commit(head)):
                    continue
                diffs[item.head_sha] = {
                    str(f.old_path or f.new_path): f for f in mirror.diff(item.head_sha, head)
                }
        except (GitError, MirrorError) as exc:
            log.warning("could not compare %s with %s: %s", item.head_sha[:12], head[:12], exc)
            continue
        mapped = map_range(
            diffs[item.head_sha].get(item.path), item.path, item.start_line, item.line
        )
        result[item.id] = mapped is None
    return result


def has_posted_comments(services: Services, pr_id: int) -> bool:
    with services.sessions() as session:
        return (
            session.scalar(
                select(PostedComment.id)
                .join(PostedReview, PostedComment.posted_review_id == PostedReview.id)
                .where(PostedReview.pr_id == pr_id)
                .limit(1)
            )
            is not None
        )


def comment_view(comment: PostedComment) -> dict[str, Any]:
    return {
        "id": comment.id,
        "path": comment.path,
        "side": comment.side.value,
        "line": comment.line,
        "start_line": comment.start_line,
        "html_url": comment.html_url,
        "body": comment.body[:300],
        "outdated": comment.outdated,
        "resolved": comment.thread_resolved,
        "lines_changed": comment.anchored_lines_changed,
        "replies": comment.replies,
    }
