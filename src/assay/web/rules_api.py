"""Dismissal rules over HTTP: make one from a finding, list, change and delete them."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from assay.db.models import DismissalRule, Finding, FindingState, PullRequest
from assay.rules import RuleError, check_rule, rule_view
from assay.web.api import ServicesDep, SessionDep

router = APIRouter(prefix="/api")


class NewRuleBody(BaseModel):
    # This repository only, or every repository.
    all_repos: bool = False
    # Narrowing: at least one of these.
    same_category: bool = True
    path_glob: str | None = Field(default=None, max_length=500)
    pattern: str | None = Field(default=None, max_length=500)
    reason: str = Field(default="", max_length=2000)


class RuleChanges(BaseModel):
    enabled: bool | None = None
    path_glob: str | None = Field(default=None, max_length=500)
    pattern: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=2000)


def _clean(value: str | None) -> str | None:
    return value.strip() or None if value is not None else None


@router.post("/findings/{finding_id}/rule")
def rule_from_finding(
    finding_id: int, body: NewRuleBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    """Dismiss a finding and stop raising its kind: applies from the next analysis."""
    finding = session.get(Finding, finding_id)
    if finding is None:
        raise HTTPException(404, "finding not found")
    category = finding.category if body.same_category else None
    path_glob, pattern = _clean(body.path_glob), _clean(body.pattern)
    try:
        check_rule(category, path_glob, pattern)
    except RuleError as exc:
        raise HTTPException(422, str(exc)) from exc
    pr = session.get(PullRequest, finding.pr_id)
    if pr is None:  # pragma: no cover - foreign key
        raise HTTPException(404, "pull request not found")
    rule = DismissalRule(
        repo_id=None if body.all_repos else pr.repo_id,
        category=category,
        path_glob=path_glob,
        pattern=pattern,
        reason=body.reason.strip(),
        example_title=finding.title[:500],
    )
    session.add(rule)
    finding.state = FindingState.DISMISSED
    session.flush()
    view = rule_view(rule)
    session.commit()
    services.events.bump()
    return view


@router.get("/rules")
def list_rules(session: SessionDep) -> list[dict[str, Any]]:
    return [rule_view(r) for r in session.scalars(select(DismissalRule).order_by(DismissalRule.id))]


@router.patch("/rules/{rule_id}")
def change_rule(
    rule_id: int, body: RuleChanges, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    rule = session.get(DismissalRule, rule_id)
    if rule is None:
        raise HTTPException(404, "rule not found")
    path_glob = _clean(body.path_glob) if body.path_glob is not None else rule.path_glob
    pattern = _clean(body.pattern) if body.pattern is not None else rule.pattern
    try:
        check_rule(rule.category, path_glob, pattern)
    except RuleError as exc:
        raise HTTPException(422, str(exc)) from exc
    rule.path_glob, rule.pattern = path_glob, pattern
    if body.enabled is not None:
        rule.enabled = body.enabled
    if body.reason is not None:
        rule.reason = body.reason.strip()
    session.flush()
    view = rule_view(rule)
    session.commit()
    services.events.bump()
    return view


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: int, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    """Delete a rule. Findings it hid stay as they are until the next analysis."""
    rule = session.get(DismissalRule, rule_id)
    if rule is None:
        raise HTTPException(404, "rule not found")
    for finding in session.scalars(select(Finding).where(Finding.rule_id == rule_id)):
        finding.rule_id = None
    session.delete(rule)
    session.commit()
    services.events.bump()
    return {"deleted": rule_id}
