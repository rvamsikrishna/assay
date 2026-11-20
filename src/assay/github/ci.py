"""CI results and linked issues for a PR, as review context (Phase 4, step 3).

CI: every check run and commit status on the head commit. For the failed ones, their title,
summary and annotations: CI tools put failing test names and the file and line of a failure
there, so the reviewers learn not just that CI failed but what failed and where. Test names
appear only when the CI emits annotations (most test reporters can).

Linked issues: the issues the PR says it closes, from GitHub's own link (GraphQL
closingIssuesReferences, which also covers issues linked by hand in the sidebar). When that
cannot be read, the closing keywords in the PR description ("Fixes #12", "closes acme/api#3").

Fine-grained tokens cannot read check runs (they have no Checks permission). For them, the
overall state comes from GitHub's rollup (GraphQL), and for GitHub Actions, with the Actions
read permission, the failed jobs, their failed steps and the end of each failed step's log,
where most test runners print the names of the tests that failed. Annotations, with their
files and lines, need a token that can read check runs (classic, or a GitHub App).

Commit statuses and issues need the Commit statuses and Issues read permissions. Whatever
cannot be read is named in the report instead of failing the analysis.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Final

from assay.github.rest import GitHubAuthError, GitHubError, GitHubNotFoundError, GitHubRest
from assay.github.urls import PrRef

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
MAX_LOG_LINES: Final = 60
MAX_LOG_CHARS: Final = 6000
MAX_LOG_BYTES: Final = 500_000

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
    kind: str  # check (a check run), status (a commit status) or actions (an Actions job)
    conclusion: str
    url: str
    title: str = ""
    summary: str = ""
    annotations: list[Annotation] = field(default_factory=list)
    # Actions jobs: the end of the failed step's log.
    log: str = ""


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


# --- when check runs cannot be read: GitHub Actions and the rollup ---------------------------

_TIMESTAMP_RE = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ?")
# Terminal colour codes, with or without the escape character a log viewer may have dropped.
_ANSI_RE = re.compile(r"\x1b?\[[0-9;]*m")
_ROLLUP_QUERY: Final = """
query($owner: String!, $name: String!, $oid: GitObjectID!) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) { ... on Commit { statusCheckRollup { state } } }
  }
}
"""
_ROLLUP_STATES: Final = {
    "SUCCESS": "success",
    "FAILURE": "failure",
    "ERROR": "failure",
    "PENDING": "pending",
    "EXPECTED": "pending",
}
_SEVERITY: Final = {"none": 0, "success": 1, "pending": 2, "failure": 3}


def rollup_state(rest: GitHubRest, ref: PrRef, sha: str) -> str | None:
    """GitHub's overall CI state for a commit (all checks and statuses), or None if unreadable.

    It can be read without the Checks permission that fine-grained tokens lack.
    """
    variables = {"owner": ref.owner, "name": ref.repo, "oid": sha}
    try:
        reply = rest.request(
            "POST", "/graphql", json={"query": _ROLLUP_QUERY, "variables": variables}
        ).json()
        rollup = reply["data"]["repository"]["object"]["statusCheckRollup"]
    except (GitHubError, ValueError, KeyError, TypeError):
        return None
    if rollup is None:
        return "none"
    return _ROLLUP_STATES.get(str(rollup.get("state")))


def log_tail(raw: str, step: str) -> str:
    """The end of one step's output in a job log, without timestamps or group markers."""
    lines = [_ANSI_RE.sub("", _TIMESTAMP_RE.sub("", line.rstrip("\r"))) for line in raw.split("\n")]
    start = next((i for i in range(len(lines) - 1, -1, -1) if lines[i] == f"##[group]{step}"), None)
    section = lines if start is None else lines[start + 1 :]
    if start is not None:
        # The step opens with an echo of its command and environment, up to its endgroup.
        echoed = next((i for i, line in enumerate(section) if line == "##[endgroup]"), -1)
        section = section[echoed + 1 :]
    # The step ends where the next one starts; without the step, the whole log is its end.
    later = ("##[group]Run ", "##[group]Post ", "Post job cleanup")
    end = next(
        (i for i, line in enumerate(section) if start is not None and line.startswith(later)),
        len(section),
    )
    kept = [
        line.replace("##[error]", "error: ").replace("##[warning]", "warning: ")
        for line in section[:end]
        if line.strip() and not line.startswith(("##[endgroup]", "##[group]"))
    ]
    return _clip("\n".join(kept[-MAX_LOG_LINES:]), MAX_LOG_CHARS)


def _job_log(rest: GitHubRest, ref: PrRef, job_id: int, step: str) -> str:
    path = f"/repos/{ref.owner}/{ref.repo}/actions/jobs/{job_id}/logs"
    try:
        raw = rest.download(path, MAX_LOG_BYTES).decode("utf-8", errors="replace")
    except GitHubError:
        return ""
    return log_tail(raw, step)


def _count_actions(rest: GitHubRest, ref: PrRef, sha: str, tally: _Tally) -> None:
    """Failed GitHub Actions jobs on the commit, with their failed steps and log tails.

    Raises GitHubAuthError or GitHubNotFoundError without the Actions permission.
    """
    runs = rest.get_json(
        f"/repos/{ref.owner}/{ref.repo}/actions/runs", params={"head_sha": sha, "per_page": 50}
    )
    for run in runs.get("workflow_runs") or []:
        name = _str(run.get("name")) or "workflow"
        if run.get("status") != "completed":
            tally.pending.append(name)
            continue
        if _str(run.get("conclusion")) not in FAILED_CONCLUSIONS:
            tally.passed += 1
            continue
        jobs = rest.get_json(f"/repos/{ref.owner}/{ref.repo}/actions/runs/{run['id']}/jobs")
        for job in jobs.get("jobs") or []:
            conclusion = _str(job.get("conclusion"))
            if conclusion not in FAILED_CONCLUSIONS:
                continue
            steps = [
                _str(s.get("name"))
                for s in job.get("steps") or []
                if _str(s.get("conclusion")) in FAILED_CONCLUSIONS
            ]
            job_id = _int(job.get("id"))
            tally.failed.append(
                FailedCheck(
                    name=f"{name} / {_str(job.get('name')) or 'job'}",
                    kind="actions",
                    conclusion=conclusion,
                    url=_str(job.get("html_url")),
                    title=f"Failed step: {', '.join(steps)}" if steps else "",
                    log=_job_log(rest, ref, job_id, steps[0]) if job_id and steps else "",
                )
            )


def _without_checks(
    rest: GitHubRest, ref: PrRef, sha: str, tally: _Tally
) -> tuple[bool, str | None]:
    """When check runs cannot be read: GitHub Actions details, and the overall state.

    Returns whether Actions could be read, and the rollup state.
    """
    try:
        _count_actions(rest, ref, sha, tally)
        actions = True
    except (GitHubAuthError, GitHubNotFoundError):
        actions = False
    return actions, rollup_state(rest, ref, sha)


def _worst(*states: str | None) -> str:
    known = [s for s in states if s in _SEVERITY]
    return max(known, key=lambda s: _SEVERITY[s]) if known else "none"


def ci_report(rest: GitHubRest, ref: PrRef, sha: str) -> CiReport:
    """Check runs and commit statuses on a commit, with what failed and where.

    Each source is used when it can be read. When check runs cannot be (a fine-grained
    token), GitHub Actions and the rollup state stand in for them.
    """
    runs, combined, missing = _read(rest, f"/repos/{ref.owner}/{ref.repo}/commits/{sha}")
    tally = _Tally()
    _count_runs(rest, ref, runs, tally)
    _count_statuses(combined, tally)
    rollup: str | None = None
    # Actions covers only Actions' own check runs; others are seen only through the rollup.
    checks_unseen = "Checks" in missing
    if checks_unseen:
        actions, rollup = _without_checks(rest, ref, sha, tally)
        if actions:
            missing.remove("Checks")
    if len(missing) == 2 and rollup is None:
        return CiReport(
            "unknown",
            problem=NO_PERMISSION.format(
                what="CI results", permission="Actions and Commit statuses"
            ),
        )
    if "Checks" in missing:
        tally.problem = NO_PERMISSION.format(what="GitHub Actions", permission="Actions")
    elif missing:
        tally.problem = NO_PERMISSION.format(what="commit statuses", permission="Commit statuses")
    failed, pending = tally.failed, tally.pending
    total = len(failed) + len(pending) + tally.passed
    counted = "failure" if failed else "pending" if pending else "success" if total else "none"
    # The rollup also covers checks that could not be listed (other apps' check runs).
    overall = _worst(counted, rollup)
    unsure = (checks_unseen and rollup is None) or "Commit statuses" in missing
    if unsure and overall in ("success", "none"):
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
