"""The follow-up review over HTTP (assay.follow_up): start it, check your own points, settle
a comment, and write your reply in its thread. Nothing here posts; replies go out with your
next post (github.posting)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from assay.db.models import CommentReply, PostedComment, PullRequest
from assay.db.types import utcnow
from assay.follow_up.ledger import SETTLE_CHOICES
from assay.follow_up.points import MAX_TEXT, PointsError, queue_points
from assay.follow_up.replies import request_follow_up
from assay.pipeline.common import PipelineError
from assay.web.api import NotifyDep, ServicesDep, SessionDep

router = APIRouter(prefix="/api")

MAX_REPLY_CHARS = 20_000


class PointsBody(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class SettleBody(BaseModel):
    # reply_accepted, dropped, or null to let the comment stand again.
    settled: str | None


class ReplyBody(BaseModel):
    # Empty discards the reply waiting to go out.
    body: str = Field(max_length=MAX_REPLY_CHARS)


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


def _posted_comment(session: Session, comment_id: int) -> PostedComment:
    comment = session.get(PostedComment, comment_id)
    if comment is None:
        raise HTTPException(404, "posted comment not found")
    return comment


@router.put("/posted-comments/{comment_id}/settled")
def settle(
    comment_id: int, body: SettleBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    comment = _posted_comment(session, comment_id)
    if body.settled is not None and body.settled not in SETTLE_CHOICES:
        raise HTTPException(422, f"settled must be one of {', '.join(SETTLE_CHOICES)}, or null")
    comment.settled = body.settled
    comment.settled_at = utcnow() if body.settled else None
    session.commit()
    services.events.bump()
    return {"settled": comment.settled}


@router.put("/posted-comments/{comment_id}/reply")
def put_reply(
    comment_id: int, body: ReplyBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    """Your reply waiting to go out in this comment's thread: written, changed or discarded."""
    comment = _posted_comment(session, comment_id)
    waiting = next((r for r in comment.replies_drafted if r.state == "selected"), None)
    text = body.body.strip()
    if not text:
        if waiting is not None:
            waiting.state = "discarded"
        session.commit()
        services.events.bump()
        return {"reply": None}
    if waiting is None:
        waiting = CommentReply(posted_comment_id=comment.id, body=text)
        session.add(waiting)
    else:
        waiting.body = text
    session.commit()
    services.events.bump()
    return {"reply": {"id": waiting.id, "body": waiting.body, "state": waiting.state}}
