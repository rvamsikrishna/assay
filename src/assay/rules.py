"""Dismissal memory: "don't raise this kind of thing here again" (Phase 4, step 5).

A rule is made from a finding the reviewer dismisses: in this repository or all of them, and
narrowed by its category, a path pattern and text in the finding (at least one). From then
on, a finding a rule matches is hidden in the suppressed state: still stored, counted and
viewable, never drafted or counted in the verdict.

One safeguard: a rule never hides a confirmed high or critical finding. Matches below high
are hidden before verification (so they use no verification slot); high and critical ones
are verified first and hidden only when the verifier did not confirm them.
"""

from __future__ import annotations

from collections import Counter
from fnmatch import fnmatchcase
from typing import Any, Final

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    DismissalRule,
    Finding,
    FindingState,
    PullRequest,
    Severity,
)
from assay.db.types import utcnow
from assay.review.categories import CATEGORIES
from assay.services import Services

MAX_TEXT: Final = 500


class RuleError(ValueError):
    """A rule that cannot be saved; the message is shown to the user."""


def check_rule(category: str | None, path_glob: str | None, pattern: str | None) -> None:
    if category is not None and category not in CATEGORIES:
        raise RuleError(f"unknown category {category!r}")
    if not (category or (path_glob or "").strip() or (pattern or "").strip()):
        raise RuleError("narrow the rule by category, files or text, so it cannot hide everything")
    for value in (path_glob, pattern):
        if value is not None and len(value) > MAX_TEXT:
            raise RuleError(f"keep patterns under {MAX_TEXT} characters")


def matches(rule: DismissalRule, finding: Finding, repo_id: int) -> bool:
    if not rule.enabled or (rule.repo_id is not None and rule.repo_id != repo_id):
        return False
    if rule.category and finding.category != rule.category:
        return False
    if rule.path_glob and not fnmatchcase(finding.path or "", rule.path_glob.strip()):
        return False
    if rule.pattern:
        text = " ".join([finding.title, finding.why_it_matters, finding.detail]).lower()
        if rule.pattern.strip().lower() not in text:
            return False
    return True


def describe(rule: DismissalRule) -> str:
    """The rule in words, for lists and for the finding it hid."""
    parts = [
        f"{CATEGORIES.get(rule.category, rule.category)} findings" if rule.category else "findings"
    ]
    if rule.path_glob:
        parts.append(f"in {rule.path_glob}")
    if rule.pattern:
        parts.append(f'mentioning "{rule.pattern}"')
    parts.append(f"in {rule.repo.full_name}" if rule.repo is not None else "in every repository")
    return " ".join(parts)


def rules_for(session: Session, repo_id: int) -> list[DismissalRule]:
    return list(
        session.scalars(
            select(DismissalRule)
            .where(
                DismissalRule.enabled.is_(True),
                or_(DismissalRule.repo_id.is_(None), DismissalRule.repo_id == repo_id),
            )
            .order_by(DismissalRule.id)
        )
    )


def _high(finding: Finding) -> bool:
    return finding.severity.rank >= Severity.HIGH.rank


def stage_rules(services: Services, run_id: int) -> None:
    """Before verification: hide what the rules match, except high and critical findings."""
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        pr = session.get(PullRequest, run.pr_id) if run is not None else None
        if pr is None:  # pragma: no cover - the run and its PR exist while it runs
            return
        repo_id = pr.repo_id
        findings = list(session.scalars(select(Finding).where(Finding.run_id == run_id)))
        # A resumed run applies the rules afresh.
        for finding in findings:
            if finding.rule_id is not None:
                finding.rule_id = None
                if finding.state is FindingState.SUPPRESSED:
                    finding.state = FindingState.OPEN
        rules = rules_for(session, repo_id)
        if not rules:
            return
        for finding in findings:
            if finding.state is not FindingState.OPEN:
                continue
            rule = next((r for r in rules if matches(r, finding, repo_id)), None)
            if rule is None:
                continue
            finding.rule_id = rule.id
            if not _high(finding):
                finding.state = FindingState.SUPPRESSED


def settle_after_verification(session: Session, run_id: int) -> None:
    """Hide high and critical matches the verifier did not confirm, and count every hit."""
    findings = list(
        session.scalars(
            select(Finding).where(Finding.run_id == run_id, Finding.rule_id.is_not(None))
        )
    )
    for finding in findings:
        if finding.state is FindingState.OPEN and finding.verification.get("status") != "confirmed":
            finding.state = FindingState.SUPPRESSED
    hits = Counter(f.rule_id for f in findings if f.state is FindingState.SUPPRESSED)
    for rule_id, count in hits.items():
        rule = session.get(DismissalRule, rule_id)
        if rule is not None:
            rule.hits += count
            rule.last_hit_at = utcnow()


def rule_view(rule: DismissalRule) -> dict[str, Any]:
    return {
        "id": rule.id,
        "repo": rule.repo.full_name if rule.repo is not None else None,
        "repo_id": rule.repo_id,
        "category": rule.category,
        "path_glob": rule.path_glob,
        "pattern": rule.pattern,
        "reason": rule.reason,
        "example_title": rule.example_title,
        "enabled": rule.enabled,
        "hits": rule.hits,
        "last_hit_at": rule.last_hit_at.isoformat() if rule.last_hit_at else None,
        "description": describe(rule),
    }
