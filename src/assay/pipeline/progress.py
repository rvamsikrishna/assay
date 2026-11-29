"""Live progress of a running analysis: stage times, agent states and their latest steps.

Every write here is its own short transaction, so the PR page sees it while the work goes on,
and each one nudges the change feed (throttled per run) so open pages refetch.
"""

from __future__ import annotations

import threading
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from assay.db.engine import session_scope
from assay.db.models import AgentRun, AgentRunStatus, AnalysisRun, LlmCall
from assay.db.types import utcnow
from assay.services import Services

ACTIVITY_KEPT = 20
ACTIVITY_MAX_CHARS = 200
# An agent's activity list is read, extended and written back. Several threads can log for one
# agent at once (the verifier's checks run in parallel), so without this lock one thread's write
# can drop another's line. Every writer is in this process, so a process lock is enough.
_activity_lock = threading.Lock()


def notify(services: Services, run_id: int, *, final: bool = False) -> None:
    services.events.bump_soon(("run", run_id), final=final)


def activity_line(text: str) -> dict[str, Any]:
    line = " ".join(text.split())
    if len(line) > ACTIVITY_MAX_CHARS:
        line = line[: ACTIVITY_MAX_CHARS - 1] + "…"
    return {"at": utcnow().isoformat(), "text": line}


def with_line(activity: list[Any], text: str) -> list[Any]:
    """The activity list with one more line, keeping only the latest."""
    return [*activity, activity_line(text)][-ACTIVITY_KEPT:]


def add_activity(services: Services, agent_run_id: int, text: str) -> None:
    with _activity_lock, session_scope(services.sessions) as session:
        agent_run = session.get(AgentRun, agent_run_id)
        if agent_run is None:
            return
        agent_run.activity = with_line(list(agent_run.activity), text)
        run_id = agent_run.run_id
    notify(services, run_id)


def start_agent(services: Services, agent_run_id: int, text: str) -> None:
    """The agent's work begins: it shows as running from now."""
    with _activity_lock, session_scope(services.sessions) as session:
        agent_run = session.get(AgentRun, agent_run_id)
        if agent_run is None:
            return
        agent_run.status = AgentRunStatus.RUNNING
        agent_run.started_at = utcnow()
        agent_run.finished_at = None
        agent_run.activity = with_line(list(agent_run.activity), text)
        run_id = agent_run.run_id
    notify(services, run_id, final=True)


def requeue(session: Session, agent_run: AgentRun) -> None:
    """Make an unfinished row from an interrupted attempt wait to run again.

    Its earlier calls stay in the run's cost log but no longer count as this agent's.
    """
    session.execute(
        update(LlmCall).where(LlmCall.agent_run_id == agent_run.id).values(agent_run_id=None)
    )
    agent_run.status = AgentRunStatus.QUEUED
    agent_run.started_at = None
    agent_run.finished_at = None
    agent_run.activity = []


def stop_unfinished(services: Services, run_id: int) -> None:
    """The run failed: agents still running will not finish this time."""
    with _activity_lock, session_scope(services.sessions) as session:
        rows = session.scalars(
            select(AgentRun).where(
                AgentRun.run_id == run_id, AgentRun.status == AgentRunStatus.RUNNING
            )
        )
        for agent_run in rows:
            agent_run.status = AgentRunStatus.QUEUED
            agent_run.activity = with_line(list(agent_run.activity), "stopped: the run failed")


def stage_started(services: Services, run_id: int, stage: str) -> None:
    _stamp_stage(services, run_id, stage, {"started_at": utcnow().isoformat(), "finished_at": None})
    notify(services, run_id, final=True)


def stage_finished(services: Services, run_id: int, stage: str) -> None:
    _stamp_stage(services, run_id, stage, {"finished_at": utcnow().isoformat()})


def _stamp_stage(services: Services, run_id: int, stage: str, values: dict[str, Any]) -> None:
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is None:
            return
        stages = dict(run.config.get("stages", {}))
        stages[stage] = {**stages.get(stage, {}), **values}
        run.config = {**run.config, "stages": stages}
