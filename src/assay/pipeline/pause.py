"""An analysis stopped by the plan's usage limit pauses, and carries on after the reset.

Through the user's Claude Code, a long analysis can meet the plan's usage limit. The gateway then
holds every call back until the limit resets (llm.gateway), so the stage under way ends quickly,
with the calls it could not make failed. Rather than run later stages on that work, the run
pauses. It builds on how a run interrupted by a crash resumes:

- the stage is not recorded as finished, so the run carries on from it, skipping the stages
  before (pipeline.analysis records the last finished stage);
- what the limit stopped is made to wait again, and what finished is kept. The review stage runs
  only agents whose rows are not finished, and of an agent reviewing a large PR in groups only
  the groups it has no result for; verification checks only findings not yet decided. So an
  agent the limit stopped is queued again, without the results of the groups it stopped, and a
  finding whose check it stopped is undecided again;
- the run's job is queued again for just after the reset (Job.not_before).

The other stages that call the model make one call, or calls that build on each other (triage,
the plan, the explanation, the diagram, anchor recovery, the merge), and run again whole.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    Finding,
    Job,
    JobStatus,
    RunStatus,
)
from assay.db.types import utcnow
from assay.llm.gateway import USAGE_LIMIT_NOTE
from assay.pipeline.progress import with_line
from assay.services import Services

# Where a paused run keeps when the limit resets and the stage it stopped in.
PAUSE_KEY: Final = "paused"
# The job waits a little past the reset, so its first call does not meet the limit again.
RESUME_MARGIN: Final = timedelta(seconds=30)
REVIEW_STAGE: Final = "review"
VERIFY_STAGE: Final = "verify"
CANCELLED_WHILE_PAUSED: Final = "cancelled by you while paused for the usage limit"


def stopped_by_limit(text: object) -> bool:
    """Whether an error says the usage limit stopped the call (llm.gateway.USAGE_LIMIT_NOTE)."""
    return isinstance(text, str) and USAGE_LIMIT_NOTE in text


def pause_run(
    services: Services, run_id: int, stage: str, resets_at: datetime, job_type: str
) -> bool:
    """Pause the run at `stage` until the limit resets, and queue its job for then. False when
    there is nothing to pause: the run is gone or over (the verdict stage finishes it, and
    words its verdict without the model when it must)."""
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is None or run.status is not RunStatus.RUNNING:
            return False
        # Only the stage that runs again builds on what is reset here.
        if stage == REVIEW_STAGE:
            for agent_run in session.scalars(select(AgentRun).where(AgentRun.run_id == run_id)):
                _requeue_agent(agent_run)
        if stage == VERIFY_STAGE:
            for finding in session.scalars(select(Finding).where(Finding.run_id == run_id)):
                verification = finding.verification or {}
                if verification.get("status") == "failed" and stopped_by_limit(
                    verification.get("error")
                ):
                    finding.verification = {}
        run.status = RunStatus.PAUSED
        run.error = None
        run.config = {
            **run.config,
            PAUSE_KEY: {"until": resets_at.isoformat(), "stage": stage},
        }
        session.add(
            Job(type=job_type, payload={"run_id": run_id}, not_before=resets_at + RESUME_MARGIN)
        )
    services.events.bump()
    return True


def _requeue_agent(agent_run: AgentRun) -> None:
    """An agent the limit stopped waits to run again, keeping the groups it finished."""
    stored: dict[str, Any] = dict(agent_run.group_results or {})
    done = dict(stored.get("done") or {})
    kept = {
        index: result
        for index, result in done.items()
        if not (isinstance(result, dict) and stopped_by_limit(result.get("error")))
    }
    stopped = agent_run.status is AgentRunStatus.RUNNING or (
        agent_run.status in (AgentRunStatus.FAILED, AgentRunStatus.PARTIAL)
        and (stopped_by_limit(agent_run.error) or len(kept) < len(done))
    )
    if not stopped:
        return
    if done:
        agent_run.group_results = {**stored, "done": kept}
    agent_run.status = AgentRunStatus.QUEUED
    agent_run.error = None
    agent_run.finished_at = None
    agent_run.activity = with_line(
        list(agent_run.activity or []), "paused: the usage limit was reached"
    )


def resume_run(run: AnalysisRun) -> None:
    """The run carries on: it is no longer paused."""
    if PAUSE_KEY in (run.config or {}):
        run.config = {k: v for k, v in run.config.items() if k != PAUSE_KEY}


def paused_view(run: AnalysisRun) -> dict[str, Any] | None:
    """When a paused run carries on, and the stage it stopped in; None unless paused."""
    paused = (run.config or {}).get(PAUSE_KEY)
    if run.status is not RunStatus.PAUSED or not isinstance(paused, dict):
        return None
    return {"until": str(paused.get("until") or ""), "stage": str(paused.get("stage") or "")}


def cancel_paused(session: Session, run: AnalysisRun) -> None:
    """Stop a paused run for good, with the job that would carry it on; in the caller's
    transaction."""
    run.status = RunStatus.CANCELLED
    run.error = CANCELLED_WHILE_PAUSED
    run.finished_at = utcnow()
    resume_run(run)
    for job in session.scalars(select(Job).where(Job.status == JobStatus.QUEUED)):
        if job.payload.get("run_id") == run.id:
            job.status = JobStatus.DONE
            job.error = CANCELLED_WHILE_PAUSED
            job.finished_at = utcnow()
