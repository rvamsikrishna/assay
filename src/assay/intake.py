"""Automatic intake: PRs where your review is requested (Phase 4).

At each check for new commits (assay.updates), when the user turned intake on, GitHub's search is
asked for open PRs that request your review, once per owner with a read token. GitHub sends no
ETag for search, so this one request is never conditional; search has its own rate limit (30 a
minute), apart from the one the rest of the app uses, and one search per owner per check is far
below it. Each PR the app does not know yet is added and an analysis is queued, which follows
the spending limits like any other: the cap per analysis, and waiting for approval above the
estimate threshold.

PRs the app already knows are left alone, whatever their status: new commits on them are the
update check's business, and a PR you set aside stays set aside. Drafts wait until they are
ready, and PRs in repositories you have no token for are skipped, since nothing could read them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.app_settings import Intake, intake_settings, save_intake_status
from assay.db.engine import session_scope
from assay.db.models import PullRequest, Repo
from assay.db.types import utcnow
from assay.github.rest import GitHubError, GitHubRest
from assay.github.urls import PrRef, PrUrlError, parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis
from assay.secrets import SecretError
from assay.services import Services

log = logging.getLogger(__name__)

# Open PRs, not in archived repositories, where you or one of your teams is asked to review.
QUERY: Final = "is:pr is:open review-requested:@me archived:false"
# New PRs taken in by one check; the rest wait for the next one, so turning intake on with a
# long backlog does not queue dozens of analyses at once.
MAX_NEW_PER_CHECK: Final = 5


@dataclass(frozen=True)
class Requested:
    ref: PrRef
    title: str
    author: str
    draft: bool


def requested_reviews(rest: GitHubRest) -> list[Requested]:
    """Open PRs requesting the token owner's review, most recently updated first (one page)."""
    data = rest.get_json(
        "/search/issues", {"q": QUERY, "sort": "updated", "order": "desc", "per_page": 100}
    )
    found: list[Requested] = []
    for item in data.get("items", []) if isinstance(data, dict) else []:
        try:
            ref = parse_pr_ref(str(item.get("html_url", "")))
        except PrUrlError:
            continue
        user = item.get("user")
        found.append(
            Requested(
                ref=ref,
                title=str(item.get("title") or ""),
                author=str(user.get("login", "")) if isinstance(user, dict) else "",
                draft=bool(item.get("draft", False)),
            )
        )
    return found


def _known(session: Session, ref: PrRef) -> bool:
    return (
        session.scalar(
            select(PullRequest.id)
            .join(Repo)
            .where(
                Repo.owner == ref.owner.lower(),
                Repo.name == ref.repo.lower(),
                PullRequest.number == ref.number,
            )
        )
        is not None
    )


def _search(services: Services, owners: list[str]) -> tuple[list[Requested], list[str]]:
    """Every owner's answer, without repeats, and what failed."""
    found: dict[str, Requested] = {}
    errors: list[str] = []
    for owner in owners:
        try:
            with services.github(owner) as rest:
                for item in requested_reviews(rest):
                    found.setdefault(item.ref.key, item)
        except (GitHubError, SecretError) as exc:
            log.warning("searching review requests with the %s token failed: %s", owner, exc)
            errors.append(f"{owner}: {exc}")
    return list(found.values()), errors


def _admit(
    session: Session, services: Services, wanted: Intake, owners: list[str], found: list[Requested]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    added: list[dict[str, Any]] = []
    skipped = {"known": 0, "draft": 0, "not_listed": 0, "no_token": 0, "later": 0}
    for item in found:
        ref = item.ref
        name = ref.full_name.lower()
        if ref.owner.lower() not in owners:
            reason = "no_token"
        elif wanted.repos and name not in wanted.repos:
            reason = "not_listed"
        elif _known(session, ref):
            reason = "known"
        elif item.draft:
            reason = "draft"
        elif len(added) >= MAX_NEW_PER_CHECK:
            reason = "later"
        else:
            pr = get_or_create_pr(session, services, ref)
            pr.title, pr.author, pr.intake_at = item.title, item.author, utcnow()
            run = queue_analysis(session, services, pr)
            added.append({"pr_id": pr.id, "run_id": run.id, "repo": name, "number": ref.number})
            continue
        skipped[reason] += 1
    return added, skipped


def take_in(services: Services) -> dict[str, Any] | None:
    """Add the PRs requesting your review that the app does not know yet; None when off.

    Returns what it did, which is also kept for the settings page.
    """
    with session_scope(services.sessions) as session:
        wanted = intake_settings(session)
    if not wanted.enabled:
        return None
    owners = sorted({owner.lower() for owner in services.github_owners()})
    found, errors = _search(services, owners)
    if not owners:
        errors.append("no GitHub read token is set up: run uv run assay secrets setup")
    with session_scope(services.sessions) as session:
        added, skipped = _admit(session, services, wanted, owners, found)
        status = {
            "checked_at": utcnow().isoformat(),
            "found": len(found),
            "added": added,
            "skipped": {reason: n for reason, n in skipped.items() if n},
            "errors": errors,
        }
        save_intake_status(session, status)
    services.events.bump()
    return status
