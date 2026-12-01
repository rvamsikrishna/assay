"""The persistent job queue and its worker threads (PLAN.md section 2, "Jobs").

Jobs live in the `jobs` table. A job left `running` by a crash is re-queued on start, and an
analysis resumes at its last finished stage. Threads are used rather than the event loop: the
work is blocking git and HTTP calls, and Windows event loops cannot always run subprocesses.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from sqlalchemy import case, or_, select, update

from assay.chat.conversation import CHAT_JOB, answer
from assay.db.engine import session_scope
from assay.db.models import ACTIVE_RUN_STATUSES, AnalysisRun, Job, JobStatus, RunStatus
from assay.db.types import utcnow
from assay.features import OVERVIEW_JOB, coordinate_run, write_overview
from assay.follow_up.points import POINTS_JOB, check_points
from assay.follow_up.replies import FOLLOW_UP_JOB, after_analysis, run_follow_up
from assay.intake import take_in
from assay.pipeline.analysis import ANALYSE_JOB, run_analysis
from assay.pipeline.drafts import GENERATE_JOB, generate_drafts
from assay.pipeline.progress import stop_unfinished
from assay.pipeline.trial import TRIAL_JOB, run_trial
from assay.probe.planner import PROBE_INTERPRET_JOB, PROBE_SUGGEST_JOB, interpret, suggest
from assay.probe.service import PROBE_RUN_JOB, queue_reruns, run_probe
from assay.services import Services
from assay.updates import CHECK_JOB, run_check_job

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
Handler = Callable[[Services, dict[str, Any]], None]

# Long jobs nobody is waiting on in the moment. Every other job (a chat answer, drafts, a probe,
# a check for new commits) is something the user just asked for, so it goes first, and one
# worker thread takes only those, so a queue of analyses never makes a chat answer wait.
BACKGROUND_JOBS: frozenset[str] = frozenset({ANALYSE_JOB, TRIAL_JOB, OVERVIEW_JOB, FOLLOW_UP_JOB})


def _check(services: Services, payload: dict[str, Any]) -> None:
    """Check PRs for new commits; a check of every PR also takes in new review requests."""
    run_check_job(services, payload)
    if payload.get("pr_ids") is None:
        take_in(services)


def _analyse(services: Services, payload: dict[str, Any]) -> None:
    """Analyse; once done, run the PR's probes again at the new head (assay.probe.service).

    Whether it finished or failed, the PR's feature may now need cross-checks or its overview
    (assay.features), and a follow-up review waiting for it carries on (assay.follow_up).
    """
    run_id = int(payload["run_id"])
    try:
        run_analysis(services, run_id)
    finally:
        coordinate_run(services, run_id)
        after_analysis(services, run_id)
    queue_reruns(services, run_id)


DEFAULT_HANDLERS: dict[str, Handler] = {
    ANALYSE_JOB: _analyse,
    GENERATE_JOB: lambda services, payload: generate_drafts(
        services, int(payload["run_id"]), only_shortlisted=bool(payload.get("only_shortlisted"))
    ),
    CHAT_JOB: lambda services, payload: answer(services, int(payload["conversation_id"])),
    TRIAL_JOB: lambda services, payload: run_trial(services, int(payload["trial_id"])),
    CHECK_JOB: _check,
    POINTS_JOB: lambda services, payload: check_points(services, int(payload["points_id"])),
    FOLLOW_UP_JOB: run_follow_up,
    OVERVIEW_JOB: lambda services, payload: write_overview(services, int(payload["group_id"])),
    PROBE_RUN_JOB: lambda services, payload: run_probe(services, int(payload["run_id"])),
    PROBE_SUGGEST_JOB: lambda services, payload: suggest(services, int(payload["target_id"])),
    PROBE_INTERPRET_JOB: lambda services, payload: interpret(
        services, int(payload["target_id"]), str(payload["text"])
    ),
}


def requeue_interrupted(services: Services) -> int:
    """Put jobs left running back in the queue; give up on ones that keep crashing.

    An analysis given up on fails its run too: a run left "running" with no job behind it would
    block every later analysis of the PR (queue_analysis returns the active run).
    """
    given_up: list[int] = []
    with session_scope(services.sessions) as session:
        count = 0
        for job in session.scalars(select(Job).where(Job.status == JobStatus.RUNNING)):
            count += 1
            if job.attempts >= MAX_ATTEMPTS:
                job.status = JobStatus.FAILED
                job.error = "interrupted too many times"
                job.finished_at = utcnow()
                if job.type == ANALYSE_JOB and "run_id" in job.payload:
                    given_up.append(int(job.payload["run_id"]))
            else:
                job.status = JobStatus.QUEUED
    for run_id in given_up:
        _fail_run(services, run_id, "the analysis was interrupted too many times")
    return count


def fail_orphaned_runs(services: Services) -> list[int]:
    """Fail runs shown as queued or running that no queued or running job will carry on.

    That happens when a job and its run fall out of step: a crash between the two writes, or a
    job given up on by an older version. A run waiting for the cost go-ahead has no job by design;
    a paused one has its job queued for after the usage limit resets.
    """
    with services.sessions() as session:
        live = session.scalars(
            select(Job.payload).where(
                Job.type == ANALYSE_JOB, Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
            )
        )
        carried = {int(p["run_id"]) for p in live if "run_id" in p}
        stuck = [
            run_id
            for run_id in session.scalars(
                select(AnalysisRun.id).where(
                    AnalysisRun.status.in_([RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.PAUSED])
                )
            )
            if run_id not in carried
        ]
    for run_id in stuck:
        _fail_run(services, run_id, "the analysis stopped without finishing; analyse it again")
    return stuck


def _fail_run(services: Services, run_id: int, reason: str) -> None:
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is None or run.status not in ACTIVE_RUN_STATUSES:
            return
        run.status = RunStatus.FAILED
        run.error = reason
        run.finished_at = utcnow()
    stop_unfinished(services, run_id)
    services.events.bump()


def claim_next(
    services: Services, *, interactive_only: bool = False
) -> tuple[int, str, dict[str, Any]] | None:
    """Atomically take the next queued job: the user's requests first, then the oldest. A job
    queued for later (a paused analysis) waits for its time."""
    background = case((Job.type.in_(BACKGROUND_JOBS), 1), else_=0)
    with session_scope(services.sessions) as session:
        query = select(Job.id).where(
            Job.status == JobStatus.QUEUED,
            or_(Job.not_before.is_(None), Job.not_before <= utcnow()),
        )
        if interactive_only:
            query = query.where(Job.type.not_in(BACKGROUND_JOBS))
        oldest = query.order_by(background, Job.id).limit(1).scalar_subquery()
        row = session.execute(
            update(Job)
            .where(Job.id == oldest, Job.status == JobStatus.QUEUED)
            .values(status=JobStatus.RUNNING, attempts=Job.attempts + 1, started_at=utcnow())
            .returning(Job.id, Job.type, Job.payload)
        ).first()
    if row is None:
        return None
    return int(row[0]), str(row[1]), dict(row[2])


def run_job(
    services: Services,
    handlers: dict[str, Handler],
    job_id: int,
    job_type: str,
    payload: dict[str, Any],
) -> None:
    error: str | None = None
    handler = handlers.get(job_type)
    if handler is None:
        error = f"unknown job type {job_type!r}"
    else:
        try:
            handler(services, payload)
        except Exception as exc:  # a failed job must not kill the worker
            log.exception("job %s (%s) failed", job_id, job_type)
            error = f"{type(exc).__name__}: {exc}"[:4000]
    with session_scope(services.sessions) as session:
        job = session.get(Job, job_id)
        if job is not None:
            job.status = JobStatus.FAILED if error else JobStatus.DONE
            job.error = error
            job.finished_at = utcnow()
    services.events.bump()


class Worker:
    def __init__(
        self,
        services: Services,
        *,
        threads: int = 2,
        interactive_threads: int = 1,
        handlers: dict[str, Handler] | None = None,
        poll_seconds: float = 2.0,
    ) -> None:
        self._services = services
        self._handlers = handlers or DEFAULT_HANDLERS
        self._count = threads
        # Extra threads that take only the user's requests (see BACKGROUND_JOBS).
        self._interactive = interactive_threads
        self._poll = poll_seconds
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        requeue_interrupted(self._services)
        fail_orphaned_runs(self._services)
        lanes = [False] * self._count + [True] * self._interactive
        for index, interactive_only in enumerate(lanes):
            thread = threading.Thread(
                target=self._loop,
                args=(interactive_only,),
                name=f"assay-worker-{index}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def wake(self) -> None:
        self._wake.set()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout)
        self._threads.clear()

    def _loop(self, interactive_only: bool) -> None:
        while not self._stop.is_set():
            claimed = claim_next(self._services, interactive_only=interactive_only)
            if claimed is None:
                self._wake.wait(self._poll)
                self._wake.clear()
                continue
            run_job(self._services, self._handlers, *claimed)
