"""Spending over HTTP: the cost report, the spending settings, and decisions on large runs."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from assay.app_settings import SettingsError, save_spending, spending
from assay.costs import cost_report
from assay.db.models import AnalysisRun, Job, RunStatus
from assay.db.types import utcnow
from assay.pipeline.analysis import ANALYSE_JOB
from assay.web.api import NotifyDep, ServicesDep, SessionDep

router = APIRouter(prefix="/api")


class SpendingBody(BaseModel):
    cap_usd: float
    ask_above_usd: float


class DecisionBody(BaseModel):
    # all: every agent that would run; required: security and correctness only; skip: nothing.
    choice: Literal["all", "required", "skip"]


@router.get("/costs")
def costs(session: SessionDep) -> dict[str, Any]:
    return cost_report(session)


@router.get("/settings/spending")
def get_spending(session: SessionDep) -> dict[str, Any]:
    return spending(session).to_json()


@router.put("/settings/spending")
def put_spending(body: SpendingBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    try:
        saved = save_spending(session, body.cap_usd, body.ask_above_usd)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return saved.to_json()


@router.post("/prs/{pr_id}/runs/{run_id}/decision")
def decide(
    pr_id: int,
    run_id: int,
    body: DecisionBody,
    session: SessionDep,
    services: ServicesDep,
    notify: NotifyDep,
) -> dict[str, Any]:
    """The user's answer to a large PR's cost estimate."""
    run = session.get(AnalysisRun, run_id)
    if run is None or run.pr_id != pr_id:
        raise HTTPException(404, "analysis not found")
    if run.status is not RunStatus.WAITING:
        raise HTTPException(409, "this analysis is not waiting for a decision")
    if body.choice == "skip":
        estimate = (run.config.get("estimate") or {}).get("usd")
        run.status = RunStatus.CANCELLED
        run.error = "skipped by you at the cost estimate" + (
            f" (about ${float(estimate):.2f})" if estimate is not None else ""
        )
        run.finished_at = utcnow()
    else:
        run.config = {
            **run.config,
            "approved": True,
            "only_required": body.choice == "required",
        }
        run.status = RunStatus.QUEUED
        session.add(Job(type=ANALYSE_JOB, payload={"run_id": run.id}))
    session.commit()
    notify()
    services.events.bump()
    return {"status": run.status.value}
