"""Posting a review (feature 9). The only code path that reads the GitHub write token.

One call to GitHub's create-review endpoint, after these checks:
- the PR head is still the analysed commit;
- every comment is anchored inside the diff (others move into the review body);
- no draft repeats a comment already on the PR;
- the user has no pending review on the PR, which GitHub would reject.

Your replies in the threads of comments you posted earlier (assay.follow_up) go out in the
same post, one call each, since a review cannot carry them. They are part of what the preview
shows and of its fingerprint. With only replies to send, no review is created.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from assay import secrets
from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    CommentReply,
    DraftComment,
    DraftState,
    MyStatus,
    PostedComment,
    PostedReview,
    PrSnapshot,
    PrThread,
    PullRequest,
    ReviewEvent,
    RunStatus,
    Severity,
    Side,
)
from assay.db.types import utcnow
from assay.git.diff_parse import DiffFile, DiffSide
from assay.github.reader import GitHubReader, ReviewComment
from assay.github.rest import GitHubError, GitHubRest
from assay.github.urls import PrRef
from assay.review.categories import CATEGORIES
from assay.review.untrusted import safe_markdown
from assay.services import Services

DUPLICATE_SIMILARITY = 0.6

# One post at a time per PR: a double click must not create two reviews.
_locks_guard = threading.Lock()
_post_locks: dict[int, threading.Lock] = {}


def _post_lock(pr_id: int) -> threading.Lock:
    with _locks_guard:
        return _post_locks.setdefault(pr_id, threading.Lock())


def default_writer(owner: str) -> GitHubRest:
    """GitHub client with the write token. Nothing else in the app reads that token."""
    return GitHubRest(secrets.get_github_write_token(owner), writable=True)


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
class PlannedReply:
    """Your reply in the thread of a comment you posted before."""

    reply_id: int
    in_reply_to: int
    path: str
    line: int
    body: str

    def to_payload(self) -> dict[str, Any]:
        return {"in_reply_to": self.in_reply_to, "body": self.body}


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
    replies: list[PlannedReply] = field(default_factory=list)
    moved_to_body: list[int] = field(default_factory=list)
    duplicates: list[Duplicate] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    reviews_posted: int = 0

    @property
    def fingerprint(self) -> str:
        """Identity of what would be sent. Posting requires the one the user previewed."""
        material: dict[str, Any] = {
            "payload": self.payload,
            "snapshot": self.snapshot_id,
            "reviews_posted": self.reviews_posted,
        }
        # Only when there are replies, so a fingerprint without them stays as it was.
        if self.replies:
            material["replies"] = [[r.reply_id, *r.to_payload().values()] for r in self.replies]
        return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()

    @property
    def creates_review(self) -> bool:
        """Whether a review is posted: not when there are only replies to send."""
        return bool(self.comments or self.body or self.event is not ReviewEvent.COMMENT)

    @property
    def payload(self) -> dict[str, Any]:
        return {
            "commit_id": self.commit_id,
            "event": self.event.value,
            "body": self.body,
            "comments": [c.to_payload() for c in self.comments],
        }


# The first line of every comment made from a finding: badges for how serious it is, what that
# asks of the author, and its heading, so the PR shows at a glance what blocks the merge.
# GitHub comments take no styling, so the badges are shields.io images (GitHub fetches them
# through its image proxy); the alt text stands in if they do not load. The URLs carry only
# these fixed words. Assay's preview draws them itself without loading them (Markdown.tsx).
SHIELDS = "https://img.shields.io/badge/"
# Severity: (label, what it asks, colour of the label).
SEVERITY_BADGES: dict[Severity, tuple[str, str, str]] = {
    Severity.CRITICAL: ("Critical", "must fix", "b60205"),
    Severity.HIGH: ("High", "fix before merging", "d93f0b"),
    Severity.MEDIUM: ("Medium", "worth fixing", "bf8700"),
    Severity.LOW: ("Minor", "low priority", "1f6feb"),
    Severity.NIT: ("Nit", "optional", "6e7781"),
}
_MESSAGE_COLOUR = "555555"
_HEADING_COLOUR = "eaeef2"
_NIT_PREFIX = re.compile(r"^nit:\s*", re.IGNORECASE)


def _shield_text(text: str) -> str:
    """Text for a shields.io badge path: dashes and underscores doubled, spaces as underscores."""
    escaped = text.replace("-", "--").replace("_", "__").replace(" ", "_")
    return quote(escaped, safe="_-")


def _badge(alt: str, parts: list[str], colour: str, label_colour: str | None = None) -> str:
    path = "-".join([*(_shield_text(p) for p in parts), colour])
    query = "style=flat-square" + (f"&labelColor={label_colour}" if label_colour else "")
    return f"![{alt}]({SHIELDS}{path}?{query})"


def severity_tag(draft: DraftComment) -> str | None:
    """The badge line for a comment made from a finding; None if you wrote it yourself."""
    if draft.severity is None:
        return None
    label, ask, colour = SEVERITY_BADGES[draft.severity]
    badges = [_badge(f"{label}: {ask}", [label, ask], _MESSAGE_COLOUR, label_colour=colour)]
    heading = CATEGORIES.get(draft.category or "")
    if heading:
        badges.append(_badge(heading, [heading], _HEADING_COLOUR))
    return " ".join(badges)


def _text(draft: DraftComment) -> str:
    """The comment's text, without a leading "nit:" that the Nit tag already says."""
    body = safe_text(draft.current_body.strip())
    return _NIT_PREFIX.sub("", body, count=1) if draft.severity is Severity.NIT else body


def safe_text(text: str) -> str:
    """Text as it is posted, and so as the preview shows it: no raw HTML, and no image GitHub
    would fetch except the severity badges (assay.review.untrusted.safe_markdown)."""
    return safe_markdown(text, SHIELDS)


def tagged_body(draft: DraftComment) -> str:
    """The comment as posted inline: its tag line, then the text."""
    tag = severity_tag(draft)
    return f"{tag}\n\n{_text(draft)}" if tag else _text(draft)


def untagged(body: str) -> str:
    """A posted comment without its tag line, to compare with a draft's text."""
    first, _, rest = body.partition("\n")
    return rest.strip() if first.startswith("![") and f"]({SHIELDS}" in first else body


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
            score = similar(_text(draft), untagged(thread.body))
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
        # Only an analysed snapshot: a newer one from a run still in progress, or from a
        # failed run, was never assessed or previewed.
        run = session.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.pr_id == pr_id, AnalysisRun.status == RunStatus.DONE)
            .order_by(AnalysisRun.id.desc())
            .limit(1)
        )
        snapshot = (
            session.get(PrSnapshot, run.snapshot_id)
            if run is not None and run.snapshot_id is not None
            else None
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
        base_ref = pr.base_ref
        stale_threads = list(session.scalars(select(PrThread).where(PrThread.pr_id == pr_id)))
        replies = _selected_replies(session, pr_id)
        reviews_posted = int(
            session.scalar(
                select(func.count()).select_from(PostedReview).where(PostedReview.pr_id == pr_id)
            )
            or 0
        )

    plan = ReviewPlan(pr_id, snapshot.id, snapshot.head_sha, event, safe_text(body.strip()))
    plan.reviews_posted = reviews_posted
    _place_drafts(plan, drafts, files)
    plan.replies, unplaced = replies
    plan.problems.extend(unplaced)

    if (
        not plan.comments
        and not plan.body
        and not plan.replies
        and event is not ReviewEvent.APPROVE
    ):
        plan.problems.append("Nothing to post: select at least one comment or write a summary.")
    elif event is ReviewEvent.REQUEST_CHANGES and not plan.body and not plan.comments:
        plan.problems.append("A Request changes review needs a summary or comments.")

    threads: list[ReviewComment] | list[PrThread] = stale_threads
    if check_remote:
        threads = _check_remote(services, ref, plan, base_ref=base_ref, author=author)
    plan.duplicates = find_duplicates(drafts, threads)
    return plan


def _selected_replies(session: Session, pr_id: int) -> tuple[list[PlannedReply], list[str]]:
    """Your replies waiting to go out, and why any of them cannot."""
    rows = session.scalars(
        select(CommentReply)
        .join(PostedComment, CommentReply.posted_comment_id == PostedComment.id)
        .join(PostedReview, PostedComment.posted_review_id == PostedReview.id)
        .where(PostedReview.pr_id == pr_id, CommentReply.state == "selected")
        .order_by(CommentReply.id)
    )
    planned: list[PlannedReply] = []
    problems: list[str] = []
    for reply in rows:
        comment = session.get(PostedComment, reply.posted_comment_id)
        if comment is None or not reply.body.strip():
            continue
        if comment.github_comment_id is None:
            problems.append(
                f"Your reply on {comment.path} line {comment.line} cannot be sent: the comment's "
                "GitHub id is not known. Reply on GitHub instead."
            )
            continue
        planned.append(
            PlannedReply(
                reply.id,
                comment.github_comment_id,
                comment.path,
                comment.line,
                safe_text(reply.body.strip()),
            )
        )
    return planned, problems


def _place_drafts(plan: ReviewPlan, drafts: list[DraftComment], files: dict[str, DiffFile]) -> None:
    """Inline comments where GitHub will accept them; everything else goes into the body."""
    moved: list[str] = []
    for draft in drafts:
        text = with_suggestion(tagged_body(draft), draft.suggestion_code)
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
            # One list item each, so the badges go in front of the text, not on a line of their own.
            tag = severity_tag(draft)
            moved.append(f"- {f'{tag} ' if tag else ''}{where}{_text(draft)}")
    if moved:
        plan.body = "\n\n".join(p for p in (plan.body, "\n".join(moved)) if p)


def _check_remote(
    services: Services, ref: PrRef, plan: ReviewPlan, *, base_ref: str, author: str
) -> list[ReviewComment]:
    """Checks against GitHub's current state. Returns the comments already on the PR."""
    with services.github(ref.owner) as rest:
        reader = GitHubReader(rest)
        current = reader.pull(ref)
        if current.head_sha != plan.commit_id:
            plan.problems.append(
                f"The PR has new commits (head is now {current.head_sha[:12]}, analysed "
                f"{plan.commit_id[:12]}). Re-analyse before posting."
            )
        if base_ref and current.base_ref != base_ref:
            plan.problems.append(
                f"The base branch changed from {base_ref} to {current.base_ref}, so "
                "line numbers may have moved. Re-analyse before posting."
            )
        threads = reader.review_comments(ref)
        login = reader.current_login()
        if any(r.state == "PENDING" and r.author == login for r in reader.reviews(ref)):
            plan.problems.append(
                "You have a pending review on this PR on GitHub. Submit or delete it there first."
            )
        if login and login.lower() == author.lower() and plan.event is not ReviewEvent.COMMENT:
            plan.problems.append(
                "GitHub does not allow approving or requesting changes on your own PR."
            )
    return threads


@dataclass
class ReviewRequest:
    """One PR's review in a batch post, as the user previewed it."""

    pr_id: int
    label: str
    event: ReviewEvent
    body: str
    expected_fingerprint: str
    allow_duplicates: bool = False


@dataclass
class ReviewResult:
    pr_id: int
    html_url: str = ""
    error: str | None = None


@dataclass
class PostResult:
    """What one post sent: the review, unless there were only replies, and the replies."""

    review: PostedReview | None
    html_url: str
    replies_posted: int = 0
    # Replies GitHub refused, with why; the rest of the post went out.
    reply_errors: list[str] = field(default_factory=list)


def _blockers(plan: ReviewPlan, request: ReviewRequest) -> list[str]:
    problems = list(plan.problems)
    if plan.fingerprint != request.expected_fingerprint:
        problems.append("What would be sent has changed since the preview. Preview again.")
    if plan.duplicates and not request.allow_duplicates:
        problems.append(
            f"{len(plan.duplicates)} comment(s) look like comments already on the PR. "
            "Edit or discard them, or confirm posting anyway."
        )
    return problems


def post_reviews(services: Services, requests: list[ReviewRequest]) -> list[ReviewResult]:
    """Post several PRs' reviews, one per PR, as previewed together (a feature or a batch).

    GitHub cannot post them as one, so every review is checked against GitHub first and none
    is posted unless all would be. Each is then posted on its own, with the same checks as a
    single post; one that fails after that (new commits in between, say) is reported and the
    others still go."""
    problems: list[str] = []
    for request in requests:
        try:
            plan = plan_review(services, request.pr_id, request.event, request.body)
        except PostingBlockedError as exc:
            problems.extend(f"{request.label}: {p}" for p in exc.problems)
            continue
        problems.extend(f"{request.label}: {p}" for p in _blockers(plan, request))
    if problems:
        raise PostingBlockedError(problems)
    results: list[ReviewResult] = []
    for request in requests:
        try:
            posted = post_review(
                services,
                request.pr_id,
                request.event,
                request.body,
                expected_fingerprint=request.expected_fingerprint,
                allow_duplicates=request.allow_duplicates,
            )
        except PostingBlockedError as exc:
            results.append(ReviewResult(request.pr_id, error="; ".join(exc.problems)))
        except (GitHubError, secrets.SecretMissingError) as exc:
            results.append(ReviewResult(request.pr_id, error=str(exc)))
        else:
            error = "; ".join(posted.reply_errors) or None
            results.append(ReviewResult(request.pr_id, html_url=posted.html_url, error=error))
    return results


def post_review(
    services: Services,
    pr_id: int,
    event: ReviewEvent,
    body: str,
    *,
    expected_fingerprint: str,
    allow_duplicates: bool = False,
) -> PostResult:
    lock = _post_lock(pr_id)
    if not lock.acquire(blocking=False):
        raise PostingBlockedError(["A review for this PR is already being posted."])
    try:
        return _post_locked(
            services, pr_id, event, body, expected_fingerprint, allow_duplicates=allow_duplicates
        )
    finally:
        lock.release()


def _post_locked(
    services: Services,
    pr_id: int,
    event: ReviewEvent,
    body: str,
    expected_fingerprint: str,
    *,
    allow_duplicates: bool,
) -> PostResult:
    plan = plan_review(services, pr_id, event, body)
    problems = _blockers(
        plan, ReviewRequest(pr_id, "", event, body, expected_fingerprint, allow_duplicates)
    )
    if problems:
        raise PostingBlockedError(problems)

    with session_scope(services.sessions) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None:  # pragma: no cover - checked in plan_review
            raise PostingBlockedError(["pull request not found"])
        ref = PrRef(pr.repo.owner, pr.repo.name, pr.number)

    review: PostedReview | None = None
    if plan.creates_review:
        review = _send_review(services, ref, plan, event)
    sent, errors = _send_replies(services, ref, plan.replies)
    services.events.bump()
    url = review.html_url if review is not None else next((u for _i, u in sent.values()), "")
    return PostResult(review, url, len(sent), errors)


def _send_replies(
    services: Services, ref: PrRef, replies: list[PlannedReply]
) -> tuple[dict[int, tuple[int, str]], list[str]]:
    """Post each reply in its thread; record the ones GitHub took. Returns them by reply id
    ((comment id, url)) and the errors for the others."""
    sent: dict[int, tuple[int, str]] = {}
    errors: list[str] = []
    if not replies:
        return sent, errors
    with services.github_writer(ref.owner) as writer:
        for reply in replies:
            path = (
                f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/comments/"
                f"{reply.in_reply_to}/replies"
            )
            try:
                response = writer.request("POST", path, json={"body": reply.body}).json()
            except GitHubError as exc:
                errors.append(f"reply on {reply.path} line {reply.line}: {exc}")
                continue
            sent[reply.reply_id] = (int(response["id"]), str(response.get("html_url", "")))
    with session_scope(services.sessions) as session:
        for reply_id, (github_id, url) in sent.items():
            row = session.get(CommentReply, reply_id)
            if row is not None:
                row.state, row.github_comment_id, row.html_url = "posted", github_id, url
                row.posted_at = utcnow()
    return sent, errors


def _send_review(
    services: Services, ref: PrRef, plan: ReviewPlan, event: ReviewEvent
) -> PostedReview:
    pr_id = plan.pr_id
    with services.github_writer(ref.owner) as writer:
        response = writer.request(
            "POST", f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/reviews", json=plan.payload
        ).json()
    review_id = int(response["id"])

    # The PR-wide listing, filtered to this review: the per-review endpoint omits line and
    # side. The body is part of the key because two comments can share a line.
    comment_ids: dict[tuple[str, int, str, str], tuple[int, str]] = {}
    try:
        with services.github(ref.owner) as rest:
            for item in rest.paginate(f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/comments"):
                line = item.get("line") or item.get("original_line")
                if item.get("pull_request_review_id") == review_id and isinstance(line, int):
                    key = (
                        str(item.get("path")),
                        line,
                        str(item.get("side") or "RIGHT"),
                        str(item.get("body")),
                    )
                    comment_ids[key] = (int(item["id"]), str(item.get("html_url", "")))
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
            github_id, url = comment_ids.get(
                (comment.path, comment.end_line, comment.side.value, comment.body), (None, "")
            )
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
    return posted
