"""Posting a review (feature 9). The only code path that reads the GitHub write token.

One call to GitHub's create-review endpoint, after these checks:
- the PR head is still the analysed commit;
- every comment is anchored inside the diff (others move into the review body);
- no draft repeats a comment already on the PR;
- the user has no pending review on the PR, which GitHub would reject.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from prwb import secrets
from prwb.db.engine import session_scope
from prwb.db.models import (
    DraftComment,
    DraftState,
    MyStatus,
    PostedComment,
    PostedReview,
    PrSnapshot,
    PrThread,
    PullRequest,
    ReviewEvent,
    Side,
)
from prwb.git.diff_parse import DiffFile, DiffSide
from prwb.github.reader import GitHubReader, ReviewComment
from prwb.github.rest import GitHubError, GitHubRest
from prwb.github.urls import PrRef
from prwb.services import Services

DUPLICATE_SIMILARITY = 0.6


def default_writer(owner: str) -> GitHubRest:
    """GitHub client with the write token. Nothing else in the app reads that token."""
    return GitHubRest(secrets.get_github_write_token(owner))


class PostingBlockedError(Exception):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


@dataclass
class PlannedComment:
    draft_id: int
    path: str
    side: Side
    start_line: int
    end_line: int
    body: str

    def to_payload(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "path": self.path,
            "body": self.body,
            "line": self.end_line,
            "side": self.side.value,
        }
        if self.start_line < self.end_line:
            item["start_line"] = self.start_line
            item["start_side"] = self.side.value
        return item


@dataclass
class Duplicate:
    draft_id: int
    thread_author: str
    thread_url: str
    similarity: float


@dataclass
class ReviewPlan:
    pr_id: int
    snapshot_id: int
    commit_id: str
    event: ReviewEvent
    body: str
    comments: list[PlannedComment] = field(default_factory=list)
    moved_to_body: list[int] = field(default_factory=list)
    duplicates: list[Duplicate] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def payload(self) -> dict[str, Any]:
        return {
            "commit_id": self.commit_id,
            "event": self.event.value,
            "body": self.body,
            "comments": [c.to_payload() for c in self.comments],
        }


def with_suggestion(body: str, code: str | None) -> str:
    if code is None:
        return body
    fence = "```"
    while fence in code:
        fence += "`"
    return f"{body}\n\n{fence}suggestion\n{code}\n{fence}"


def _line_label(start: int | None, end: int | None) -> str:
    if start is None:
        return ""
    return f" line {start}" if start == end or end is None else f" lines {start}-{end}"


def similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.lower().split(), b.lower().split()).ratio()


def _thread_lines(thread: ReviewComment | PrThread) -> tuple[int, int] | None:
    line = thread.line if thread.line is not None else thread.original_line
    if line is None:
        return None
    start = thread.start_line if thread.start_line is not None else line
    return min(start, line), max(start, line)


def find_duplicates(
    drafts: list[DraftComment], threads: list[ReviewComment] | list[PrThread]
) -> list[Duplicate]:
    found: list[Duplicate] = []
    for draft in drafts:
        if draft.path is None or draft.start_line is None or draft.end_line is None:
            continue
        for thread in threads:
            if thread.path != draft.path:
                continue
            if (
                thread.side is not None
                and draft.side is not None
                and str(thread.side) != draft.side.value
            ):
                continue
            lines = _thread_lines(thread)
            if lines is None or lines[1] < draft.start_line or draft.end_line < lines[0]:
                continue
            score = similar(draft.current_body, thread.body)
            if score >= DUPLICATE_SIMILARITY:
                found.append(Duplicate(draft.id, thread.author, thread.html_url, round(score, 2)))
                break
    return found


def plan_review(
    services: Services, pr_id: int, event: ReviewEvent, body: str, *, check_remote: bool = True
) -> ReviewPlan:
    with session_scope(services.sessions) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None:
            raise PostingBlockedError(["pull request not found"])
        snapshot = session.scalar(
            select(PrSnapshot)
            .where(PrSnapshot.pr_id == pr_id)
            .order_by(PrSnapshot.id.desc())
            .limit(1)
        )
        if snapshot is None:
            raise PostingBlockedError(["the PR has not been analysed yet"])
        drafts = list(
            session.scalars(
                select(DraftComment)
                .where(
                    DraftComment.pr_id == pr_id,
                    DraftComment.snapshot_id == snapshot.id,
                    DraftComment.state == DraftState.SELECTED,
                )
                .order_by(DraftComment.path, DraftComment.start_line, DraftComment.id)
            )
        )
        files = {f.path: f for f in (DiffFile.from_json(item) for item in snapshot.files)}
        ref = PrRef(pr.repo.owner, pr.repo.name, pr.number)
        author = pr.author
        stale_threads = list(session.scalars(select(PrThread).where(PrThread.pr_id == pr_id)))

    plan = ReviewPlan(pr_id, snapshot.id, snapshot.head_sha, event, body.strip())
    moved: list[str] = []
    for draft in drafts:
        text = with_suggestion(draft.current_body.strip(), draft.suggestion_code)
        diff_file = files.get(draft.path or "")
        side = draft.side or Side.RIGHT
        commentable = (
            diff_file is not None
            and draft.start_line is not None
            and draft.end_line is not None
            and diff_file.hunk_containing(DiffSide(side.value), draft.start_line, draft.end_line)
            is not None
        )
        if commentable and draft.path and draft.start_line and draft.end_line:
            plan.comments.append(
                PlannedComment(draft.id, draft.path, side, draft.start_line, draft.end_line, text)
            )
        else:
            plan.moved_to_body.append(draft.id)
            where = (
                f"`{draft.path}`{_line_label(draft.start_line, draft.end_line)}: "
                if draft.path
                else ""
            )
            moved.append(f"- {where}{draft.current_body.strip()}")
    if moved:
        plan.body = "\n\n".join(p for p in (plan.body, "\n".join(moved)) if p)

    if not plan.comments and not plan.body and event is not ReviewEvent.APPROVE:
        plan.problems.append("Nothing to post: select at least one comment or write a summary.")
    if (
        event in (ReviewEvent.COMMENT, ReviewEvent.REQUEST_CHANGES)
        and not plan.body
        and not plan.comments
    ):
        plan.problems.append("A Comment or Request changes review needs a summary or comments.")

    threads: list[ReviewComment] | list[PrThread] = stale_threads
    if check_remote:
        with services.github(ref.owner) as rest:
            reader = GitHubReader(rest)
            current = reader.pull(ref)
            if current.head_sha != plan.commit_id:
                plan.problems.append(
                    f"The PR has new commits (head is now {current.head_sha[:12]}, analysed "
                    f"{plan.commit_id[:12]}). Re-analyse before posting."
                )
            threads = reader.review_comments(ref)
            login = reader.current_login()
            if any(r.state == "PENDING" and r.author == login for r in reader.reviews(ref)):
                plan.problems.append(
                    "You have a pending review on this PR on GitHub. "
                    "Submit or delete it there first."
                )
            if login and login.lower() == author.lower() and event is not ReviewEvent.COMMENT:
                plan.problems.append(
                    "GitHub does not allow approving or requesting changes on your own PR."
                )
    plan.duplicates = find_duplicates(drafts, threads)
    return plan


def post_review(
    services: Services, pr_id: int, event: ReviewEvent, body: str, *, allow_duplicates: bool = False
) -> PostedReview:
    plan = plan_review(services, pr_id, event, body)
    problems = list(plan.problems)
    if plan.duplicates and not allow_duplicates:
        problems.append(
            f"{len(plan.duplicates)} comment(s) look like comments already on the PR. "
            "Edit or discard them, or confirm posting anyway."
        )
    if problems:
        raise PostingBlockedError(problems)

    with session_scope(services.sessions) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None:  # pragma: no cover - checked in plan_review
            raise PostingBlockedError(["pull request not found"])
        ref = PrRef(pr.repo.owner, pr.repo.name, pr.number)

    with services.github_writer(ref.owner) as writer:
        response = writer.request(
            "POST", f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/reviews", json=plan.payload
        ).json()
    review_id = int(response["id"])

    comment_ids: dict[tuple[str, int], tuple[int, str]] = {}
    try:
        with services.github(ref.owner) as rest:
            for item in rest.paginate(
                f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/reviews/{review_id}/comments"
            ):
                line = item.get("line") or item.get("original_line")
                if isinstance(line, int):
                    comment_ids[(str(item.get("path")), line)] = (
                        int(item["id"]),
                        str(item.get("html_url", "")),
                    )
    except GitHubError:
        pass  # the review is posted; comment links are a convenience

    with session_scope(services.sessions) as session:
        posted = PostedReview(
            pr_id=pr_id,
            head_sha=plan.commit_id,
            event=event,
            body=plan.body,
            github_review_id=review_id,
            html_url=str(response.get("html_url", "")),
        )
        session.add(posted)
        session.flush()
        for comment in plan.comments:
            github_id, url = comment_ids.get((comment.path, comment.end_line), (None, ""))
            session.add(
                PostedComment(
                    posted_review_id=posted.id,
                    draft_id=comment.draft_id,
                    github_comment_id=github_id,
                    html_url=url,
                    path=comment.path,
                    side=comment.side,
                    line=comment.end_line,
                    start_line=comment.start_line
                    if comment.start_line < comment.end_line
                    else None,
                    body=comment.body,
                )
            )
        posted_ids = [c.draft_id for c in plan.comments] + plan.moved_to_body
        for draft in session.scalars(select(DraftComment).where(DraftComment.id.in_(posted_ids))):
            draft.state = DraftState.POSTED
        pr = session.get(PullRequest, pr_id)
        if pr is not None:
            pr.my_status = {
                ReviewEvent.APPROVE: MyStatus.APPROVED,
                ReviewEvent.REQUEST_CHANGES: MyStatus.CHANGES_REQUESTED,
                ReviewEvent.COMMENT: MyStatus.POSTED,
            }[event]
            pr.last_reviewed_sha = plan.commit_id
            pr.review_body = ""
        session.flush()
    services.events.bump()
    return posted
