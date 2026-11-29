"""The follow-up review you start after the author responds (Follow-up, step 4).

One button does it all, as a job:
1. check the PR on GitHub; if it has commits the last analysis did not see, queue an
   incremental analysis and pick up again once it is done (`after_analysis`). That analysis
   marks your comments' findings fixed or still open and finds anything new;
2. read the PR's review comments again, so the author's latest replies are in;
3. for each comment of yours whose thread the author answered last, and that is not fixed or
   settled, ask the model whether the reply holds, with your comment, the replies and the
   tools to read the code as it is now. The answer is reply_holds, comment_stands or partly,
   with the reason and a reply you could post. Nothing is posted: you decide (step 5).

Sending the replies to the model is what you agree to by starting the follow-up; they go
through the gateway's masking like everything else.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from functools import partial
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.chat.tools import ChatTools
from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, Job, JobStatus, PostedComment, PullRequest, RunStatus
from assay.db.types import utcnow
from assay.follow_up.asking import Answer, Question, ask_with_tools
from assay.follow_up.ledger import CommentState, comment_states
from assay.git.mirror import MirrorError
from assay.git.runner import GitError
from assay.github.posting import untagged
from assay.github.rest import GitHubError
from assay.llm.gateway import SystemBlock
from assay.outcomes import refresh
from assay.pipeline.analysis import queue_analysis
from assay.pipeline.common import (
    PipelineError,
    context_pack_for,
    load_snapshot_view,
    local_mirror,
)
from assay.pipeline.drafts import latest_done_run
from assay.pipeline.specialists import run_in_parallel
from assay.review.prompts import REPLY_CHECK, SHARED_PREAMBLE
from assay.review.schema import REPLY_CHECK_SCHEMA, ReplyCheckOutput
from assay.services import Services
from assay.updates import UpdateError, check_pr

log = logging.getLogger(__name__)

FOLLOW_UP_JOB: Final = "follow_up"
MAX_REPLY_CHECKS: Final = 10
_REPLY_CHARS: Final = 4000
_BUSY: Final = ("queued", "running", "analysing")


def request_follow_up(services: Services, pr_id: int) -> dict[str, Any]:
    """Queue a follow-up review, unless one is already under way. Returns its status."""
    with session_scope(services.sessions) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None:
            raise PipelineError(f"pull request {pr_id} not found")
        current = dict(pr.follow_up or {})
        if current.get("status") in _BUSY and _job_pending(session, pr_id):
            return current
        pr.follow_up = {"status": "queued", "requested_at": utcnow().isoformat()}
        session.add(Job(type=FOLLOW_UP_JOB, payload={"pr_id": pr_id}))
        return dict(pr.follow_up)


def _job_pending(session: Session, pr_id: int) -> bool:
    """A follow-up job, or the analysis it waits for, is still queued or running."""
    for job in session.scalars(
        select(Job).where(Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]))
    ):
        if job.type == FOLLOW_UP_JOB and job.payload.get("pr_id") == pr_id:
            return True
        run_id = job.payload.get("run_id")
        run = session.get(AnalysisRun, run_id) if isinstance(run_id, int) else None
        if run is not None and run.pr_id == pr_id and run.config.get("follow_up"):
            return True
    return False


def _update(services: Services, pr_id: int, **fields: Any) -> None:  # noqa: ANN401 - JSON
    with session_scope(services.sessions) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is not None:
            pr.follow_up = {**(pr.follow_up or {}), **fields}
    services.events.bump()


def run_follow_up(services: Services, payload: dict[str, Any]) -> None:
    pr_id = int(payload["pr_id"])
    _update(services, pr_id, status="running", error=None)
    try:
        if payload.get("after_run") is None and _analyse_first(services, pr_id):
            return
        refresh(services, pr_id)
        checked, cost = check_replies(services, pr_id)
    except (GitHubError, GitError, MirrorError, UpdateError, PipelineError) as exc:
        log.warning("follow-up of PR %s failed: %s", pr_id, exc)
        _update(services, pr_id, status="failed", error=str(exc), finished_at=utcnow().isoformat())
        return
    _update(
        services,
        pr_id,
        status="done",
        checked=checked,
        cost_usd=round(cost, 6),
        finished_at=utcnow().isoformat(),
    )


def _analyse_first(services: Services, pr_id: int) -> bool:
    """Queue an analysis when GitHub has commits the last one did not see; True if queued."""
    check_pr(services, pr_id)
    with session_scope(services.sessions) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None or not pr.update_info:
            return False
        run = queue_analysis(session, services, pr)
        run.config = {**run.config, "follow_up": True}
        pr.follow_up = {**(pr.follow_up or {}), "status": "analysing", "run_id": run.id}
    services.events.bump()
    return True


def after_analysis(services: Services, run_id: int) -> None:
    """The analysis a follow-up waited for has stopped: carry on, or say why not."""
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is None or not run.config.get("follow_up"):
            return
        pr = session.get(PullRequest, run.pr_id)
        if pr is None:  # pragma: no cover - foreign key
            return
        if run.status is RunStatus.DONE:
            pr.follow_up = {**(pr.follow_up or {}), "status": "queued"}
            session.add(Job(type=FOLLOW_UP_JOB, payload={"pr_id": pr.id, "after_run": run_id}))
        elif run.status in (RunStatus.FAILED, RunStatus.CANCELLED):
            pr.follow_up = {
                **(pr.follow_up or {}),
                "status": "failed",
                "error": "the analysis of the new commits did not finish",
                "finished_at": utcnow().isoformat(),
            }
    services.events.bump()


# --- the reply checks -----------------------------------------------------------------------


def brief_for(state: CommentState) -> str:
    """What the model gets about one conversation."""
    comment = state.comment
    finding = state.finding
    data = {
        "your_comment": {
            "path": comment.path,
            "side": "base" if comment.side.value == "LEFT" else "head",
            "lines_when_posted": [comment.start_line or comment.line, comment.line],
            "posted_on_commit": state.review.head_sha[:12],
            "severity": finding.severity.value if finding is not None else None,
            "text": untagged(comment.body),
        },
        "status_now": {"status": state.status, "reason": state.reason},
        "replies": [
            {
                "from": "reviewer"
                if state.reviewer and reply.author.lower() == state.reviewer.lower()
                else "author",
                "text": reply.body[:_REPLY_CHARS],
            }
            for reply in state.replies
        ],
    }
    return "The conversation (JSON):\n" + json.dumps(data, indent=1)


def check_replies(services: Services, pr_id: int) -> tuple[int, float]:
    """Ask about every reply waiting, up to the cap. Returns how many were asked and the cost."""
    with services.sessions() as session:
        todo = [s for s in comment_states(session, pr_id) if s.reply_unchecked]
        run = latest_done_run(session, pr_id)
        if not todo or run is None or run.snapshot_id is None:
            return 0, 0.0
        view = load_snapshot_view(session, run.snapshot_id)
        asks = [
            (s.comment.id, s.last_reply.github_id if s.last_reply else 0, brief_for(s))
            for s in todo[:MAX_REPLY_CHECKS]
        ]
    pack = context_pack_for(services, view)
    mirror = local_mirror(services, view)
    system = [
        SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True),
        SystemBlock(REPLY_CHECK),
    ]
    answers: dict[int, Answer] = {}

    def task(comment_id: int, brief: str, on_start: Callable[[], None]) -> None:
        on_start()
        tools = ChatTools(mirror, view.head_sha, view.merge_base_sha)
        question = Question(
            purpose="reply_check",
            model=services.model("verifier", view.repo_id),
            system=system,
            brief=brief,
            schema=REPLY_CHECK_SCHEMA,
            effort=services.settings.verify_effort,
        )
        answers[comment_id] = ask_with_tools(services, question, tools.run)

    run_in_parallel([partial(task, comment_id, brief) for comment_id, _r, brief in asks])
    with session_scope(services.sessions) as session:
        for comment_id, reply_id, _brief in asks:
            comment = session.get(PostedComment, comment_id)
            answer = answers.get(comment_id)
            if comment is not None and answer is not None:
                comment.reply_check = _stored(answer, reply_id, view.head_sha)
    return len(asks), sum(a.cost_usd for a in answers.values())


def _stored(answer: Answer, reply_id: int, head_sha: str) -> dict[str, Any]:
    checked_at = utcnow().isoformat()
    output = None
    if answer.data is not None:
        try:
            output = ReplyCheckOutput.model_validate(answer.data)
        except ValueError:
            output = None
    if output is None:
        # No reply id: the next follow-up asks again.
        return {
            "verdict": "failed",
            "reason": answer.error or "the answer did not match the schema",
            "suggested_reply": "",
            "reply_id": None,
            "head_sha": head_sha,
            "checked_at": checked_at,
        }
    return {
        "verdict": output.verdict,
        "reason": output.reason.strip(),
        "suggested_reply": output.suggested_reply.strip(),
        "reply_id": reply_id,
        "head_sha": head_sha,
        "checked_at": checked_at,
    }
