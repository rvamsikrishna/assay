"""Change tracking over HTTP: check PRs for new commits now, and how often to check."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from prwb.app_settings import SettingsError, save_updates_settings, updates_settings
from prwb.db.models import PullRequest
from prwb.updates import queue_check
from prwb.web.api import NotifyDep, ServicesDep, SessionDep

router = APIRouter(prefix="/api")


class UpdatesBody(BaseModel):
    poll_minutes: int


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


@router.put("/settings/updates")
def put_updates(body: UpdatesBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    try:
        saved = save_updates_settings(session, body.poll_minutes)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return saved.to_json()
