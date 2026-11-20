"""Finding related changes by rules (PLAN.md section 4, "Changes that span services").

`suggest_links` proposes PRs to group with this one; the user confirms. `find_references`
spots places where the diff reaches another service through configuration or a queue, which a
text search cannot connect to a repository; the user maps them in the service map.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from assay.git.diff_parse import DiffFile, LineKind

TICKET_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-[1-9]\d{0,6})\b")
# Branch names too generic to say two PRs belong together.
_GENERIC_BRANCHES = {
    "main",
    "master",
    "develop",
    "dev",
    "staging",
    "release",
    "fix",
    "feature",
    "update",
}


@dataclass(frozen=True)
class PrFacts:
    id: int
    repo: str  # owner/name, lower case
    number: int
    title: str
    body: str
    head_ref: str
    base_ref: str
    url: str


@dataclass(frozen=True)
class LinkSuggestion:
    pr_id: int
    relation: str  # "cross-service" or "stacked"
    reasons: list[str]


def ticket_ids(*texts: str) -> set[str]:
    return {match for text in texts for match in TICKET_RE.findall(text)}


def _mentions(text: str, other: PrFacts, same_repo: bool) -> bool:
    lowered = text.lower()
    if other.url and other.url.lower() in lowered:
        return True
    if f"{other.repo}#{other.number}" in lowered:
        return True
    return same_repo and re.search(rf"(?<![\w/])#{other.number}\b", text) is not None


def suggest_links(pr: PrFacts, others: Iterable[PrFacts]) -> list[LinkSuggestion]:
    """Other PRs that look related to `pr`, with the reasons, strongest evidence first."""
    tickets = ticket_ids(pr.title, pr.head_ref, pr.body)
    suggestions: list[LinkSuggestion] = []
    for other in others:
        if other.id == pr.id:
            continue
        same_repo = other.repo == pr.repo
        reasons: list[str] = []
        relation = "cross-service"
        if same_repo and pr.base_ref and pr.base_ref == other.head_ref:
            reasons.append(
                f"this PR is based on {other.repo}#{other.number}'s branch {other.head_ref}"
            )
            relation = "stacked"
        elif same_repo and other.base_ref and other.base_ref == pr.head_ref:
            reasons.append(
                f"{other.repo}#{other.number} is based on this PR's branch {pr.head_ref}"
            )
            relation = "stacked"
        shared = sorted(tickets & ticket_ids(other.title, other.head_ref, other.body))
        if shared:
            reasons.append(f"same ticket {', '.join(shared)}")
        if (
            not same_repo
            and pr.head_ref
            and pr.head_ref == other.head_ref
            and pr.head_ref.lower() not in _GENERIC_BRANCHES
        ):
            reasons.append(f"same branch name {pr.head_ref}")
        if _mentions(pr.body, other, same_repo) or _mentions(other.body, pr, same_repo):
            reasons.append("one mentions the other")
        if reasons:
            suggestions.append(LinkSuggestion(other.id, relation, reasons))
    return sorted(suggestions, key=lambda s: -len(s.reasons))


@dataclass(frozen=True)
class Reference:
    kind: str  # "http" or "queue"
    value: str
    path: str
    line: int


_SETTING_RE = re.compile(r"\b([A-Z][A-Z0-9_]*_(?:URL|URI|HOST|ENDPOINT|BASE_URL|SERVICE|API))\b")
_TOPIC_RE = re.compile(
    r"(?i)\b(?:topic|queue|subject|channel|stream|exchange|routing_key)\w*\s*[:=(,]\s*['\"]([\w.\-:/]{3,})['\"]"
)
_HOST_RE = re.compile(r"\bhttps?://([a-z0-9][a-z0-9.-]*[a-z0-9])(?::\d+)?", re.IGNORECASE)
_IGNORED_HOSTS = ("localhost", "127.0.0.1", "example.com", "github.com", "githubusercontent.com")


def find_references(files: Iterable[DiffFile], limit: int = 30) -> list[Reference]:
    """Service references on added lines, one per distinct value."""
    found: dict[tuple[str, str], Reference] = {}
    for diff_file in files:
        for hunk in diff_file.hunks:
            for line in hunk.lines:
                if line.kind is not LineKind.ADD or line.new_no is None:
                    continue
                candidates: list[tuple[str, str]] = [
                    ("http", m) for m in _SETTING_RE.findall(line.text)
                ]
                candidates += [("queue", m) for m in _TOPIC_RE.findall(line.text)]
                candidates += [
                    ("http", host.lower())
                    for host in _HOST_RE.findall(line.text)
                    if not host.lower().endswith(_IGNORED_HOSTS)
                ]
                for kind, value in candidates:
                    key = (kind, value)
                    if key not in found:
                        found[key] = Reference(kind, value, diff_file.path, line.new_no)
                        if len(found) == limit:
                            return list(found.values())
    return list(found.values())
