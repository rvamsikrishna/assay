"""The follow-up review over HTTP (assay.follow_up): start it, and check your own points.
Nothing here posts."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from assay.db.models import PullRequest
from assay.follow_up.points import MAX_TEXT, PointsError, queue_points
from assay.follow_up.replies import request_follow_up
from assay.pipeline.common import PipelineError
from assay.web.api import NotifyDep, ServicesDep, SessionDep

router = APIRouter(prefix="/api")


class PointsBody(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)


@router.post("/prs/{pr_id}/follow-up")
def start_follow_up(pr_id: int, services: ServicesDep, notify: NotifyDep) -> dict[str, Any]:
    try:
        status = request_follow_up(services, pr_id)
    except PipelineError as exc:
        raise HTTPException(404, str(exc)) from exc
    notify()
    services.events.bump()
    return {"status": status}


@router.post("/prs/{pr_id}/points")
def check_points(
    pr_id: int, body: PointsBody, session: SessionDep, services: ServicesDep, notify: NotifyDep
) -> dict[str, Any]:
    if session.get(PullRequest, pr_id) is None:
        raise HTTPException(404, "pull request not found")
    try:
        row = queue_points(session, pr_id, body.text)
    except PointsError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    notify()
    services.events.bump()
    return {"id": row.id}
