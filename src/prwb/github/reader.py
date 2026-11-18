"""Read-only GitHub operations used by ingest and by the pre-post checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from prwb.github.rest import GitHubAuthError, GitHubNotFoundError, GitHubRest
from prwb.github.urls import PrRef

_FAILED_CONCLUSIONS = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}


@dataclass(frozen=True)
class PullInfo:
    number: int
    title: str
    body: str
    author: str
    state: str  # open, closed or merged
    draft: bool
    base_ref: str
    base_sha: str
    head_ref: str
    head_sha: str
    head_repo_full_name: str | None
    additions: int
    deletions: int
    changed_files: int
    html_url: str


@dataclass(frozen=True)
class ReviewComment:
    id: int
    in_reply_to_id: int | None
    author: str
    path: str
    side: str | None
    line: int | None
    start_line: int | None
    original_line: int | None
    commit_id: str
    body: str
    html_url: str
    created_at: datetime | None


@dataclass(frozen=True)
class ReviewSummary:
    id: int
    author: str
    state: str
    commit_id: str | None


def _str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _login(data: object) -> str:
    return _str(data, "login") if isinstance(data, dict) else ""


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def parse_pull(data: dict[str, Any]) -> PullInfo:
    base, head = data["base"], data["head"]
    state = "merged" if data.get("merged_at") else _str(data, "state") or "open"
    head_repo = head.get("repo")
    return PullInfo(
        number=int(data["number"]),
        title=_str(data, "title"),
        body=_str(data, "body"),
        author=_login(data.get("user")),
        state=state,
        draft=bool(data.get("draft", False)),
        base_ref=_str(base, "ref"),
        base_sha=_str(base, "sha"),
        head_ref=_str(head, "ref"),
        head_sha=_str(head, "sha"),
        head_repo_full_name=_str(head_repo, "full_name") if isinstance(head_repo, dict) else None,
        additions=int(data.get("additions") or 0),
        deletions=int(data.get("deletions") or 0),
        changed_files=int(data.get("changed_files") or 0),
        html_url=_str(data, "html_url"),
    )


def parse_review_comment(data: dict[str, Any]) -> ReviewComment:
    side = data.get("side")
    return ReviewComment(
        id=int(data["id"]),
        in_reply_to_id=_int_or_none(data.get("in_reply_to_id")),
        author=_login(data.get("user")),
        path=_str(data, "path"),
        side=side if side in ("LEFT", "RIGHT") else None,
        line=_int_or_none(data.get("line")),
        start_line=_int_or_none(data.get("start_line")),
        original_line=_int_or_none(data.get("original_line")),
        commit_id=_str(data, "commit_id"),
        body=_str(data, "body"),
        html_url=_str(data, "html_url"),
        created_at=_parse_time(data.get("created_at")),
    )


class GitHubReader:
    def __init__(self, rest: GitHubRest) -> None:
        self._rest = rest

    def pull(self, ref: PrRef) -> PullInfo:
        return parse_pull(self._rest.get_json(f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}"))

    def review_comments(self, ref: PrRef) -> list[ReviewComment]:
        path = f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/comments"
        return [parse_review_comment(item) for item in self._rest.paginate(path)]

    def reviews(self, ref: PrRef) -> list[ReviewSummary]:
        path = f"/repos/{ref.owner}/{ref.repo}/pulls/{ref.number}/reviews"
        return [
            ReviewSummary(
                id=int(item["id"]),
                author=_login(item.get("user")),
                state=_str(item, "state"),
                commit_id=item.get("commit_id"),
            )
            for item in self._rest.paginate(path)
        ]

    def default_branch(self, owner: str, repo: str) -> str:
        data = self._rest.get_json(f"/repos/{owner}/{repo}")
        branch = data.get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise ValueError(f"{owner}/{repo} has no default branch")
        return branch

    def current_login(self) -> str:
        return _login(self._rest.get_json("/user"))

    def ci_status(self, ref: PrRef, sha: str) -> str:
        """failure, pending, success, none, or unknown when the token cannot read checks."""
        base = f"/repos/{ref.owner}/{ref.repo}/commits/{sha}"
        try:
            runs = list(self._rest.paginate(f"{base}/check-runs"))
            combined = self._rest.get_json(f"{base}/status")
        except (GitHubAuthError, GitHubNotFoundError):
            return "unknown"

        states: list[str] = []
        for run in runs:
            if run.get("status") != "completed":
                states.append("pending")
            elif run.get("conclusion") in _FAILED_CONCLUSIONS:
                states.append("failure")
            else:
                states.append("success")
        if int(combined.get("total_count") or 0) > 0:
            combined_state = _str(combined, "state")
            states.append("failure" if combined_state in ("failure", "error") else combined_state)

        for state in ("failure", "pending", "success"):
            if state in states:
                return state
        return "none"
