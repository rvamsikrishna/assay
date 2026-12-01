"""An analysis that meets the plan's usage limit pauses, and carries on after the reset
(pipeline.pause), through the user's Claude Code."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay import jobs
from assay.app_settings import save_reviews_test_files, save_spending
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    Finding,
    Job,
    JobStatus,
    LlmCall,
    RunStatus,
)
from assay.github.urls import parse_pr_ref
from assay.jobs import DEFAULT_HANDLERS, claim_next, fail_orphaned_runs, run_job
from assay.llm.claude_code import ClaudeCodeCall, ClaudeCodeResult, UsageLimitError
from assay.llm.gateway import CLAUDE_CODE_SOURCE, LimitReachedError, LlmGateway, LlmRequest
from assay.pipeline import analysis
from assay.pipeline.analysis import ANALYSE_JOB, get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.budget import spent
from assay.pipeline.pause import CANCELLED_WHILE_PAUSED, RESUME_MARGIN, pause_run
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from assay.web.views import run_view
from tests.harness import Harness, Scenario, agent_slug
from tests.test_claude_code import HarnessRunner
from tests.test_grouping import BIG_PR, RULES_BUDGET

LIMIT = "Claude Code failed (HTTP 429): You've hit your 5-hour limit · resets in 2h"
WAIT = timedelta(hours=2)


class LimitedRunner(HarnessRunner):
    """The harness's answers through Claude Code, until the plan's usage limit is met at the
    first call `trips` picks; only answered calls are recorded."""

    def __init__(self, h: Harness, trips: Callable[[ClaudeCodeCall], bool]) -> None:
        super().__init__(h)
        self.trips = trips
        self.tripped = False

    def __call__(self, call: ClaudeCodeCall) -> ClaudeCodeResult:
        if not self.tripped and self.trips(call):
            self.tripped = True
            raise UsageLimitError(LIMIT)
        return super().__call__(call)


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now


def _through_claude_code(h: Harness, runner: HarnessRunner, clock: Clock) -> None:
    h.services.llm = LlmGateway(
        h.anthropic.client(),
        h.sessions,
        source=lambda: CLAUDE_CODE_SOURCE,
        claude_code=runner,
        now=clock,
    )
    with session_scope(h.sessions) as session:
        # Each fake run costs $0.25: room for every call of the analysis.
        save_spending(session, 100.0, 100.0)


def _queue(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run = queue_analysis(session, h.services, pr)
        run.config = {**run.config, "approved": True}
        return run.id


def _run(h: Harness, run_id: int) -> AnalysisRun:
    with h.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        session.expunge(run)
        return run


def _rows(h: Harness, run_id: int) -> dict[str, AgentRun]:
    with h.sessions() as session:
        rows = session.scalars(select(AgentRun).where(AgentRun.run_id == run_id)).all()
        for row in rows:
            session.expunge(row)
        return {row.agent_slug: row for row in rows}


def _waiting(h: Harness) -> list[Job]:
    with h.sessions() as session:
        found = session.scalars(select(Job).where(Job.status == JobStatus.QUEUED)).all()
        for job in found:
            session.expunge(job)
        return list(found)


def _later(monkeypatch: pytest.MonkeyPatch, clock: Clock, wait: timedelta) -> None:
    """Time passes, for the gateway and for the job queue."""
    clock.now += wait
    monkeypatch.setattr(jobs, "utcnow", clock)


def _work_off(h: Harness) -> None:
    """The worker takes every job it may take now."""
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


def _body(call: ClaudeCodeCall) -> dict[str, Any]:
    return {"system": [{"text": call.system}, {"text": call.prompt}]}


def _group(call: ClaudeCodeCall) -> int:
    marker = "This is group "
    start = call.system.index(marker) + len(marker)
    return int(call.system[start:].split(" ", 1)[0])


def _reviews(calls: list[ClaudeCodeCall]) -> list[tuple[str, int]]:
    """Each answered review call: the agent, and the group it reviewed."""
    return [(slug, _group(c)) for c in calls if (slug := agent_slug(_body(c))) is not None]


def _calls(h: Harness, purpose: str) -> list[LlmCall]:
    with h.sessions() as session:
        return list(session.scalars(select(LlmCall).where(LlmCall.purpose == purpose)))


def _paused_in_review(
    h: Harness, run_id: int, resets_at: datetime, runner: HarnessRunner
) -> set[str]:
    """Checks the run paused in the review and kept each agent's finished groups. Returns the
    agents that review in groups."""
    run = _run(h, run_id)
    assert run.status is RunStatus.PAUSED
    assert run.error is None
    assert run.config["paused"] == {"until": resets_at.isoformat(), "stage": "review"}
    # Nothing after the review ran on its failed work; the review runs again after the reset.
    assert run.stage == "plan"
    assert "explain" not in run.config["stages"]
    [waiting] = _waiting(h)
    assert waiting.type == ANALYSE_JOB
    assert waiting.payload == {"run_id": run_id}
    assert waiting.not_before == resets_at + RESUME_MARGIN
    # The finished groups are kept; the agents wait to review the rest.
    rows = _rows(h, run_id)
    reviewers = {slug for slug, row in rows.items() if row.group_results}
    assert {"security", "correctness", "maintainability"} <= reviewers
    for slug in reviewers:
        row = rows[slug]
        done = row.group_results["done"]
        # An agent whose rules matched only the groups it finished (lean groups) is done; the
        # others wait for the rest.
        waits = len(done) < row.group_results["total"]
        expected = AgentRunStatus.QUEUED if waits else AgentRunStatus.DONE
        assert row.status is expected, (slug, row.error)
        assert {"0", "1"} <= set(done)
        assert all(result["status"] == "done" for result in done.values())
    # Calls under way when the limit was met finished; none started after it.
    assert {1, 2} <= {group for _slug, group in _reviews(runner.calls)} <= {1, 2, 3}
    # The paused run shows what it has spent so far, and when it carries on.
    with h.sessions() as session:
        paused_run = session.get(AnalysisRun, run_id)
        assert paused_run is not None
        view = run_view(paused_run)
    assert view is not None
    assert view["status"] == "paused"
    assert view["paused"] == {"until": resets_at.isoformat(), "stage": "review"}
    assert view["cost_usd"] > 0
    assert {s["state"] for s in view["stages"][3:]} == {"pending"}
    return reviewers


class TestLargePr:
    def test_paused_mid_review_and_carried_on_after_the_reset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = Harness(tmp_path, Scenario(head_files=BIG_PR, max_context_chars=RULES_BUDGET))
        with session_scope(h.sessions) as session:
            repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
            save_reviews_test_files(session, repo_id, True)
        clock = Clock()
        # The limit is met by the first review of the third of four groups.
        runner = LimitedRunner(
            h, lambda c: agent_slug(_body(c)) is not None and "This is group 3 " in c.system
        )
        _through_claude_code(h, runner, clock)
        run_id = _queue(h)
        _work_off(h)

        reviewers = _paused_in_review(h, run_id, clock.now + WAIT, runner)
        spent_before = spent(h.services, run_id)

        # Before the reset the worker leaves it; after, it carries on from the review.
        _work_off(h)
        assert _run(h, run_id).status is RunStatus.PAUSED
        answered = len(runner.calls)
        _later(monkeypatch, clock, WAIT + RESUME_MARGIN)
        _work_off(h)

        run = _run(h, run_id)
        assert run.status is RunStatus.DONE, run.error
        assert "paused" not in run.config
        rows = _rows(h, run_id)
        for slug in reviewers:
            assert rows[slug].status is AgentRunStatus.DONE, (slug, rows[slug].error)
            assert len(rows[slug].group_results["done"]) == 4
        # No finished call was made again: each agent reviewed each group once, and triage was
        # not asked again.
        reviews = _reviews(runner.calls)
        assert Counter(reviews).most_common(1)[0][1] == 1
        # Reviewers with file rules (API, database) review only the groups those match.
        every = {"security", "correctness", "maintainability"} & reviewers
        assert {(slug, group) for slug, group in reviews if slug in every} == {
            (slug, group) for slug in every for group in (1, 2, 3, 4)
        }
        assert all(group >= 3 for _slug, group in _reviews(runner.calls[answered:]))
        assert len([c for c in _calls(h, "triage") if c.error is None]) == 1
        # The spending before the pause still counts towards the run's cost and cap.
        assert spent(h.services, run_id) > spent_before
        assert run.cost_usd == pytest.approx(spent(h.services, run_id))


class TestVerification:
    def test_checks_the_limit_stopped_are_made_after_the_reset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = Harness(tmp_path)
        clock = Clock()
        runner = LimitedRunner(h, lambda c: c.mcp is not None and c.schema is not None)
        _through_claude_code(h, runner, clock)
        run_id = _queue(h)
        _work_off(h)

        run = _run(h, run_id)
        assert run.status is RunStatus.PAUSED
        assert run.stage == "rules"
        assert run.config["paused"]["stage"] == "verify"
        with h.sessions() as session:
            findings = list(session.scalars(select(Finding).where(Finding.run_id == run_id)))
        # None is left failed by the limit: those wait to be checked again.
        assert not [f for f in findings if "usage limit" in str(f.verification.get("error"))]
        checked = [c for c in runner.calls if c.mcp is not None]

        _later(monkeypatch, clock, WAIT + RESUME_MARGIN)
        _work_off(h)
        assert _run(h, run_id).status is RunStatus.DONE
        claims = [c.prompt for c in runner.calls if c.mcp is not None]
        assert len(claims) == len(set(claims))
        assert len(claims) > len(checked)
        with h.sessions() as session:
            statuses = [
                f.verification.get("status")
                for f in session.scalars(select(Finding).where(Finding.run_id == run_id))
            ]
        assert "failed" not in statuses


class TestPausing:
    def test_a_run_started_while_the_limit_holds_waits_without_a_call(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        clock = Clock()
        runner = LimitedRunner(h, lambda _c: True)
        _through_claude_code(h, runner, clock)
        with pytest.raises(LimitReachedError):
            h.services.llm.complete_json(
                LlmRequest(
                    purpose="chat", model="m", system=[], user="hi", schema={"type": "object"}
                )
            )
        run_id = _queue(h)
        run_analysis(h.services, run_id)
        run = _run(h, run_id)
        assert run.status is RunStatus.PAUSED
        assert run.stage == ""
        assert run.config["paused"]["stage"] == "ingest"
        assert runner.calls == []

    def test_a_stage_that_fails_on_the_limit_pauses(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = Harness(tmp_path)
        resets_at = datetime.now(UTC) + WAIT

        def explain(_services: object, _run_id: int) -> None:
            raise LimitReachedError("explain: usage limit reached", resets_at)

        monkeypatch.setitem(analysis._STAGE_FUNCTIONS, "explain", explain)
        run_id = _queue(h)
        run_analysis(h.services, run_id)
        run = _run(h, run_id)
        assert run.status is RunStatus.PAUSED
        assert run.stage == "review"
        assert run.config["paused"] == {"until": resets_at.isoformat(), "stage": "explain"}

    def test_a_finished_run_is_not_paused(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _queue(h)
        run_analysis(h.services, run_id)
        assert not pause_run(h.services, run_id, "verdict", datetime.now(UTC), ANALYSE_JOB)
        assert _run(h, run_id).status is RunStatus.DONE

    def test_a_paused_run_without_its_job_fails_at_start(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        kept = _queue(h)
        _set_running(h, kept)
        lost = _queue_second(h)
        for run_id in (kept, lost):
            assert pause_run(h.services, run_id, "review", datetime.now(UTC), ANALYSE_JOB)
        with session_scope(h.sessions) as session:
            for job in session.scalars(select(Job)):
                if job.payload.get("run_id") == lost:
                    session.delete(job)
        assert fail_orphaned_runs(h.services) == [lost]
        assert _run(h, kept).status is RunStatus.PAUSED


def _set_running(h: Harness, run_id: int) -> bool:
    with session_scope(h.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        run.status = RunStatus.RUNNING
    with session_scope(h.sessions) as session:
        # The run's first job is the worker's: only the job of the pause carries it on.
        for job in session.scalars(select(Job).where(Job.status == JobStatus.QUEUED)):
            if job.payload.get("run_id") == run_id and job.not_before is None:
                job.status = JobStatus.DONE
    return True


def _queue_second(h: Harness) -> int:
    """A run of another PR, so each PR has its one active run."""
    with session_scope(h.sessions) as session:
        ref = parse_pr_ref(h.url.replace("/pull/", "/pull/9"))
        pr = get_or_create_pr(session, h.services, ref)
        session.flush()
        run = AnalysisRun(pr_id=pr.id, status=RunStatus.RUNNING)
        session.add(run)
        session.flush()
        return run.id


def _client(h: Harness) -> TestClient:
    config = SecurityConfig("t", frozenset({"testserver"}), frozenset({"http://testserver"}))
    return TestClient(
        create_app(h.services, config),
        headers={"x-assay-token": "t", "origin": "http://testserver"},
    )


class TestCancel:
    def test_cancel_a_paused_run(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _queue(h)
        _set_running(h, run_id)
        assert pause_run(h.services, run_id, "review", datetime.now(UTC) + WAIT, ANALYSE_JOB)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            pr_id = run.pr_id
        client = _client(h)
        listed = client.get(f"/api/prs/{pr_id}").json()
        assert listed["pr"]["run"]["status"] == "paused"
        assert listed["pr"]["run"]["paused"]["stage"] == "review"

        assert client.post(f"/api/prs/{pr_id}/runs/{run_id + 1}/cancel").status_code == 404
        response = client.post(f"/api/prs/{pr_id}/runs/{run_id}/cancel")
        assert response.status_code == 200
        assert response.json() == {"status": "cancelled"}
        run = _run(h, run_id)
        assert run.status is RunStatus.CANCELLED
        assert run.error == CANCELLED_WHILE_PAUSED
        assert "paused" not in run.config
        assert _waiting(h) == []
        assert client.post(f"/api/prs/{pr_id}/runs/{run_id}/cancel").status_code == 409

        # A job that slipped through does not bring it back.
        run_analysis(h.services, run_id)
        assert _run(h, run_id).status is RunStatus.CANCELLED
        # A new analysis can start.
        assert client.post(f"/api/prs/{pr_id}/analyse").json()["run_id"] != run_id
