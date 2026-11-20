"""Change tracking over HTTP: check PRs for new commits now, how often, and intake."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from assay.app_settings import (
    SettingsError,
    intake_settings,
    intake_status,
    save_intake_settings,
    save_updates_settings,
    updates_settings,
)
from assay.db.models import PullRequest
from assay.secrets import SecretError
from assay.updates import queue_check
from assay.web.api import NotifyDep, ServicesDep, SessionDep

router = APIRouter(prefix="/api")


class UpdatesBody(BaseModel):
    poll_minutes: int


class IntakeBody(BaseModel):
    enabled: bool
    repos: list[str] = Field(default_factory=list, max_length=500)


@router.post("/prs/check")
def check_all(session: SessionDep, services: ServicesDep, notify: NotifyDep) -> dict[str, Any]:
    """Check every open PR for new commits now."""
    job = queue_check(session)
    session.commit()
    notify()
    services.events.bump()
    return {"job_id": job.id}


@router.post("/prs/{pr_id}/check")
def check_one(
    pr_id: int, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    if session.get(PullRequest, pr_id) is None:
        raise HTTPException(404, "pull request not found")
    job = queue_check(session, [pr_id])
    session.commit()
    notify()
    services.events.bump()
    return {"job_id": job.id}


@router.get("/settings/updates")
def get_updates(session: SessionDep) -> dict[str, Any]:
    return updates_settings(session).to_json()


def _intake_view(session: Session, services: ServicesDep) -> dict[str, Any]:
    try:
        owners = sorted({owner.lower() for owner in services.github_owners()})
    except SecretError:  # the credential store could not be read
        owners = []
    return {
        **intake_settings(session).to_json(),
        "owners": owners,
        "status": intake_status(session),
    }


@router.get("/settings/intake")
def get_intake(session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    """Automatic intake of PRs requesting your review, with what the last one did."""
    return _intake_view(session, services)


@router.put("/settings/intake")
def put_intake(
    body: IntakeBody, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    try:
        saved = save_intake_settings(session, body.enabled, body.repos)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    if saved.enabled:
        # Look now rather than at the next scheduled check.
        queue_check(session)
    session.commit()
    if saved.enabled:
        notify()
    services.events.bump()
    return _intake_view(session, services)


@router.put("/settings/updates")
def put_updates(body: UpdatesBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    try:
        saved = save_updates_settings(session, body.poll_minutes)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return saved.to_json()
