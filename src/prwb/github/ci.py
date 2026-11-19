"""CI results and linked issues for a PR, as review context (Phase 4, step 3).

CI: every check run and commit status on the head commit. For the failed ones, their title,
summary and annotations: CI tools put failing test names and the file and line of a failure
there, so the reviewers learn not just that CI failed but what failed and where. Test names
appear only when the CI emits annotations (most test reporters can).

Linked issues: the issues the PR says it closes, from GitHub's own link (GraphQL
closingIssuesReferences, which also covers issues linked by hand in the sidebar). When that
cannot be read, the closing keywords in the PR description ("Fixes #12", "closes acme/api#3").

Both need the read token's Checks, Commit statuses and Issues permissions. Without them the
report says so instead of failing the analysis.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Final

from prwb.github.rest import GitHubAuthError, GitHubError, GitHubNotFoundError, GitHubRest
from prwb.github.urls import PrRef

FAILED_CONCLUSIONS: Final = frozenset(
    {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
)
MAX_ANNOTATIONS_PER_CHECK: Final = 30
MAX_ANNOTATIONS: Final = 60
MAX_SUMMARY_CHARS: Final = 1500
MAX_MESSAGE_CHARS: Final = 600
MAX_ISSUES: Final = 3
MAX_ISSUE_BODY_CHARS: Final = 6000
NO_PERMISSION: Final = "the read token cannot read {what}; give it {permission} read access"

_CLOSING_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+"
    r"(?:(?P<repo>[A-Za-z0-9][\w.-]*/[\w.-]+))?#(?P<number>\d+)\b",
    re.IGNORECASE,
)
_ISSUES_QUERY: Final = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      closingIssuesReferences(first: 5) {
        nodes {
          number title body state url
          repository { nameWithOwner }
          labels(first: 10) { nodes { name } }
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class Annotation:
    path: str
    start_line: int | None
    end_line: int | None
    level: str  # failure, warning or notice
    title: str
    message: str


@dataclass(frozen=True)
class FailedCheck:
    name: str
    kind: str  # check (a check run) or status (a commit status)
    conclusion: str
    url: str
    title: str = ""
    summary: str = ""
    annotations: list[Annotation] = field(default_factory=list)


@dataclass(frozen=True)
class CiReport:
    status: str  # failure, pending, success, none or unknown
    total: int = 0
    failed: list[FailedCheck] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    # Why some of it could not be read, when that happened.
    problem: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LinkedIssue:
    repo: str
    number: int
    title: str
    state: str
    url: str
    body: str
    labels: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def _annotation(data: dict[str, Any]) -> Annotation:
    return Annotation(
        path=_str(data.get("path")),
        start_line=_int(data.get("start_line")),
        end_line=_int(data.get("end_line")),
        level=_str(data.get("annotation_level")) or "notice",
        title=_clip(_str(data.get("title")), 300),
        message=_clip(_str(data.get("message")), MAX_MESSAGE_CHARS),
    )


def _annotations(rest: GitHubRest, ref: PrRef, run_id: int, room: int) -> list[Annotation]:
    path = f"/repos/{ref.owner}/{ref.repo}/check-runs/{run_id}/annotations"
    found: list[Annotation] = []
    for item in rest.paginate(path):
        if len(found) >= min(room, MAX_ANNOTATIONS_PER_CHECK):
            break
        found.append(_annotation(item))
    # Failures first: they are what made the check fail.
    return sorted(found, key=lambda a: a.level != "failure")


@dataclass
class _Tally:
    failed: list[FailedCheck] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    passed: int = 0
    problem: str | None = None


def _read(rest: GitHubRest, base: str) -> tuple[list[Any], dict[str, Any], list[str]]:
    """Check runs and the combined status, each if readable, and the permissions missing."""
    missing: list[str] = []
    try:
        runs = list(rest.paginate(f"{base}/check-runs"))
    except (GitHubAuthError, GitHubNotFoundError):
        runs, missing = [], ["Checks"]
    try:
        combined = rest.get_json(f"{base}/status")
    except (GitHubAuthError, GitHubNotFoundError):
        combined, missing = {}, [*missing, "Commit statuses"]
    return runs, combined if isinstance(combined, dict) else {}, missing


def _count_runs(rest: GitHubRest, ref: PrRef, runs: list[Any], tally: _Tally) -> None:
    room = MAX_ANNOTATIONS
    for run in runs:
        name = _str(run.get("name")) or "check"
        if run.get("status") != "completed":
            tally.pending.append(name)
            continue
        conclusion = _str(run.get("conclusion"))
        if conclusion not in FAILED_CONCLUSIONS:
            tally.passed += 1
            continue
        output = run.get("output") if isinstance(run.get("output"), dict) else {}
        annotations: list[Annotation] = []
        run_id = _int(run.get("id"))
        if run_id is not None and int(output.get("annotations_count") or 0) > 0 and room > 0:
            try:
                annotations = _annotations(rest, ref, run_id, room)
            except GitHubError as exc:
                tally.problem = f"annotations of {name} could not be read: {exc}"
            room -= len(annotations)
        tally.failed.append(
            FailedCheck(
                name=name,
                kind="check",
                conclusion=conclusion,
                url=_str(run.get("html_url")) or _str(run.get("details_url")),
                title=_clip(_str(output.get("title")), 300),
                summary=_clip(_str(output.get("summary")), MAX_SUMMARY_CHARS),
                annotations=annotations,
            )
        )


def _count_statuses(combined: dict[str, Any], tally: _Tally) -> None:
    statuses = combined.get("statuses")
    if not isinstance(statuses, list) or not statuses:
        # Only the combined state: one entry for it, if any status was reported at all.
        reported = int(combined.get("total_count") or 0) > 0
        statuses = (
            [{"state": combined.get("state"), "context": "commit status"}] if reported else []
        )
    for status in statuses:
        state = _str(status.get("state"))
        name = _str(status.get("context")) or "status"
        if state in ("failure", "error"):
            tally.failed.append(
                FailedCheck(
                    name=name,
                    kind="status",
                    conclusion=state,
                    url=_str(status.get("target_url")),
                    summary=_clip(_str(status.get("description")), MAX_SUMMARY_CHARS),
                )
            )
        elif state == "pending":
            tally.pending.append(name)
        else:
            tally.passed += 1


def ci_report(rest: GitHubRest, ref: PrRef, sha: str) -> CiReport:
    """Check runs and commit statuses on a commit, with what failed and where.

    They need two permissions; each source is used when it can be read, and a missing
    permission is named in the report.
    """
    runs, combined, missing = _read(rest, f"/repos/{ref.owner}/{ref.repo}/commits/{sha}")
    if len(missing) == 2:
        return CiReport(
            "unknown",
            problem=NO_PERMISSION.format(what="checks", permission="Checks and Commit statuses"),
        )
    tally = _Tally()
    if missing:
        tally.problem = NO_PERMISSION.format(what=missing[0].lower(), permission=missing[0])
    _count_runs(rest, ref, runs, tally)
    _count_statuses(combined, tally)
    failed, pending = tally.failed, tally.pending
    total = len(failed) + len(pending) + tally.passed
    overall = "failure" if failed else "pending" if pending else "success" if total else "none"
    if missing and overall in ("success", "none"):
        # What could not be read may have failed: only a failure or a run in progress is sure.
        overall = "unknown"
    return CiReport(overall, total, failed, pending, tally.problem)


# --- linked issues --------------------------------------------------------------------------


def _issue(repo: str, data: dict[str, Any], labels: list[str]) -> LinkedIssue:
    return LinkedIssue(
        repo=repo,
        number=int(data.get("number") or 0),
        title=_clip(_str(data.get("title")), 300),
        state=_str(data.get("state")).lower() or "open",
        url=_str(data.get("url")) or _str(data.get("html_url")),
        body=_clip(_str(data.get("body")), MAX_ISSUE_BODY_CHARS),
        labels=labels,
    )


def _from_graphql(rest: GitHubRest, ref: PrRef) -> list[LinkedIssue] | None:
    """GitHub's own link, or None when it cannot be read."""
    try:
        reply = rest.request(
            "POST",
            "/graphql",
            json={
                "query": _ISSUES_QUERY,
                "variables": {"owner": ref.owner, "name": ref.repo, "number": ref.number},
            },
        ).json()
    except (GitHubError, ValueError):
        return None
    if not isinstance(reply, dict) or reply.get("errors"):
        return None
    try:
        nodes = reply["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]
    except (KeyError, TypeError):
        return None
    issues: list[LinkedIssue] = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        repo = _str((node.get("repository") or {}).get("nameWithOwner"))
        labels = [
            _str(label.get("name"))
            for label in (node.get("labels") or {}).get("nodes") or []
            if isinstance(label, dict)
        ]
        issues.append(_issue(repo or f"{ref.owner}/{ref.repo}", node, labels))
    return issues[:MAX_ISSUES]


def closing_references(body: str, ref: PrRef) -> list[tuple[str, int]]:
    """(repo, number) for each closing keyword in a PR description, in order, without repeats."""
    found: list[tuple[str, int]] = []
    for match in _CLOSING_RE.finditer(body or ""):
        repo = match["repo"] or f"{ref.owner}/{ref.repo}"
        key = (repo, int(match["number"]))
        if key not in found:
            found.append(key)
    return found[:MAX_ISSUES]


def _from_description(rest: GitHubRest, ref: PrRef, body: str) -> list[LinkedIssue]:
    issues: list[LinkedIssue] = []
    for repo, number in closing_references(body, ref):
        try:
            data = rest.get_json(f"/repos/{repo}/issues/{number}")
        except GitHubError:
            continue
        if not isinstance(data, dict) or "pull_request" in data:
            continue  # a PR number, not an issue
        labels = [
            _str(label.get("name")) for label in data.get("labels") or [] if isinstance(label, dict)
        ]
        issues.append(_issue(repo, data, labels))
    return issues


def linked_issues(rest: GitHubRest, ref: PrRef, body: str) -> tuple[list[LinkedIssue], str | None]:
    """The issues the PR closes, and a note when they could only be guessed or not read."""
    issues = _from_graphql(rest, ref)
    if issues is not None:
        return issues, None
    guessed = _from_description(rest, ref, body)
    if closing_references(body, ref) and not guessed:
        return [], NO_PERMISSION.format(what="issues", permission="Issues")
    return guessed, None
