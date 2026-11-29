"""The live view of a running analysis: agent rows from queued to done, their steps, stage
times, live cost, the change feed's throttle, and the views built from them."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    LlmCall,
    PullRequest,
    RunStatus,
)
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import (
    STAGES,
    get_or_create_pr,
    queue_analysis,
    run_analysis,
    stage_ingest,
)
from assay.pipeline.progress import ACTIVITY_KEPT, add_activity, stop_unfinished
from assay.pipeline.specialists import stage_review, stage_triage
from assay.pipeline.verify import VERIFIER_SLUG
from assay.services import ChangeFeed
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from assay.web.views import live_agents, pr_detail, run_progress, run_view, stages_view
from tests.harness import Harness, Scenario
from tests.llm_fake import Reply

TOKEN = "test-session-token"
ORIGIN = "http://testserver"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path, Scenario(with_secret=False))


def _queue(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        return queue_analysis(session, h.services, pr).id


def _rows(h: Harness, run_id: int) -> dict[str, AgentRun]:
    with h.sessions() as session:
        return {
            a.agent_slug: a
            for a in session.scalars(select(AgentRun).where(AgentRun.run_id == run_id))
        }


def _slug(body: dict[str, Any]) -> str | None:
    system = body.get("system", [])
    if len(system) > 1 and "(agent `" in system[1]["text"]:
        rest = str(system[1]["text"]).split("(agent `", 1)[1]
        return rest.split("`", 1)[0]
    return None


def _texts(agent: AgentRun) -> list[str]:
    return [line["text"] for line in agent.activity]


class TestAgentRows:
    def test_queued_then_running_then_done(self, h: Harness) -> None:
        run_id = _queue(h)
        stage_ingest(h.services, run_id)
        stage_triage(h.services, run_id)
        planned = _rows(h, run_id)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            agents = set(run.config["agents"])
        assert {s for s, a in planned.items() if a.status is AgentRunStatus.QUEUED} == agents
        assert all(
            a.status is AgentRunStatus.SKIPPED for s, a in planned.items() if s not in agents
        )

        seen: dict[str, tuple[AgentRunStatus, list[str]]] = {}
        respond = h.anthropic.responder
        assert respond is not None

        def watching(body: dict[str, Any]) -> Reply:
            slug = _slug(body)
            if slug is not None and "tools" not in body:
                row = _rows(h, run_id)[slug]
                seen[slug] = (row.status, _texts(row))
            return respond(body)

        h.anthropic.responder = watching
        stage_review(h.services, run_id)

        assert set(seen) == agents
        for status, steps in seen.values():
            assert status is AgentRunStatus.RUNNING
            assert steps == ["waiting for the model"]
        done = _rows(h, run_id)
        with h.sessions() as session:
            calls = dict(
                session.execute(
                    select(LlmCall.purpose, LlmCall.agent_run_id).where(
                        LlmCall.run_id == run_id, LlmCall.purpose.like("review:%")
                    )
                ).all()
            )
        for slug in agents:
            row = done[slug]
            assert row.status is AgentRunStatus.DONE
            assert row.started_at is not None
            assert row.finished_at is not None
            assert row.started_at <= row.finished_at
            steps = _texts(row)
            assert steps[:2] == ["waiting for the model", "writing findings"]
            assert steps[-1].startswith("found ")
            assert calls[f"review:{slug}"] == row.id
        assert _texts(done["security"])[-1] == "found 2 findings"

    def test_each_call_is_linked_to_its_agent_when_it_is_logged(self, h: Harness) -> None:
        run_id = _queue(h)
        stage_ingest(h.services, run_id)
        stage_triage(h.services, run_id)
        linked: list[int | None] = []
        respond = h.anthropic.responder
        assert respond is not None

        def watching(body: dict[str, Any]) -> Reply:
            # Calls logged so far: each already names its agent, before any result exists.
            with h.sessions() as session:
                linked.extend(
                    session.scalars(
                        select(LlmCall.agent_run_id).where(LlmCall.purpose.like("review:%"))
                    )
                )
            return respond(body)

        h.anthropic.responder = watching
        stage_review(h.services, run_id)
        assert linked
        assert None not in linked

    def test_resume_reruns_queued_and_running_agents_only(self, h: Harness) -> None:
        run_id = _queue(h)
        run_analysis(h.services, run_id)
        with session_scope(h.sessions) as session:
            rows = {
                a.agent_slug: a
                for a in session.scalars(select(AgentRun).where(AgentRun.run_id == run_id))
            }
            rows["correctness"].status = AgentRunStatus.RUNNING
            rows["correctness"].finished_at = None
            rows["api"].status = AgentRunStatus.QUEUED
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.status, run.stage = RunStatus.RUNNING, "triage"
        before = len(h.anthropic.requests)
        run_analysis(h.services, run_id)
        again = {
            _slug(r)
            for r in h.anthropic.requests[before:]
            if "findings" in json.dumps(r.get("output_config", {}))
        }
        assert again == {"correctness", "api"}
        rows = _rows(h, run_id)
        assert rows["correctness"].status is AgentRunStatus.DONE
        # The attempt starts afresh: no steps from the interrupted one.
        assert _texts(rows["correctness"])[0] == "waiting for the model"

    def test_activity_keeps_the_latest_lines(self, h: Harness) -> None:
        run_id = _queue(h)
        stage_ingest(h.services, run_id)
        stage_triage(h.services, run_id)
        row_id = _rows(h, run_id)["security"].id
        for number in range(ACTIVITY_KEPT + 5):
            add_activity(h.services, row_id, f"step {number}\nwith  spaces")
        steps = _texts(_rows(h, run_id)["security"])
        assert len(steps) == ACTIVITY_KEPT
        assert steps[-1] == f"step {ACTIVITY_KEPT + 4} with spaces"

    def test_lines_logged_at_once_from_several_threads_are_all_kept(self, h: Harness) -> None:
        run_id = _queue(h)
        stage_ingest(h.services, run_id)
        stage_triage(h.services, run_id)
        row_id = _rows(h, run_id)["security"].id
        start = threading.Barrier(4)

        def log(worker: int) -> None:
            start.wait()
            for number in range(4):
                add_activity(h.services, row_id, f"worker {worker} step {number}")

        threads = [threading.Thread(target=log, args=(w,)) for w in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        steps = _texts(_rows(h, run_id)["security"])
        assert sum(1 for s in steps if s.startswith("worker ")) == 16

    def test_a_failed_run_stops_running_agents(self, h: Harness) -> None:
        run_id = _queue(h)
        stage_ingest(h.services, run_id)
        stage_triage(h.services, run_id)
        with session_scope(h.sessions) as session:
            row = session.scalar(
                select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "security")
            )
            assert row is not None
            row.status = AgentRunStatus.RUNNING
        stop_unfinished(h.services, run_id)
        row = _rows(h, run_id)["security"]
        assert row.status is AgentRunStatus.QUEUED
        assert _texts(row)[-1] == "stopped: the run failed"


class TestVerifier:
    def test_runs_with_steps_and_live_calls(self, h: Harness) -> None:
        run_id = _queue(h)
        seen: list[tuple[AgentRunStatus, list[str], list[int | None]]] = []
        respond = h.anthropic.responder
        assert respond is not None

        def watching(body: dict[str, Any]) -> Reply:
            if "tools" in body and body["system"][1]["text"].startswith("You check one finding"):
                row = _rows(h, run_id)[VERIFIER_SLUG]
                with h.sessions() as session:
                    calls = list(
                        session.scalars(
                            select(LlmCall.agent_run_id).where(LlmCall.purpose == "verify")
                        )
                    )
                seen.append((row.status, _texts(row), calls))
            return respond(body)

        h.anthropic.responder = watching
        run_analysis(h.services, run_id)
        assert seen
        for status, _steps, _calls in seen:
            assert status is AgentRunStatus.RUNNING
        steps = seen[-1][1]
        assert steps[0] == "2 findings to check"
        # The high finding with the tools, the medium one with the others of its kind.
        assert any(s.startswith("checking 1 of 1: ") for s in steps)
        assert all(c is not None for _status, _steps, calls in seen for c in calls)
        row = _rows(h, run_id)[VERIFIER_SLUG]
        assert row.status is AgentRunStatus.DONE
        assert row.finished_at is not None
        final = _texts(row)
        assert any(s.startswith("checking 1 together: ") for s in final)
        # Each file the verifier read is logged, from the tools' own summaries.
        assert sum(1 for s in final if "api.py" in s and not s.startswith("checking")) == 1
        assert final[-1].startswith("done: ")


class TestStagesAndCost:
    def test_stage_times_and_live_cost_while_reviewing(self, h: Harness) -> None:
        run_id = _queue(h)
        during: list[dict[str, Any]] = []
        respond = h.anthropic.responder
        assert respond is not None

        def watching(body: dict[str, Any]) -> Reply:
            if _slug(body) == "correctness" and not during:
                with h.sessions() as session:
                    run = session.get(AnalysisRun, run_id)
                    assert run is not None
                    during.append(
                        {
                            "view": run_view(run),
                            "progress": run_progress(session, run),
                            "agents": live_agents(session, run),
                        }
                    )
            return respond(body)

        h.anthropic.responder = watching
        run_analysis(h.services, run_id)
        view = during[0]["view"]
        states = {s["name"]: s["state"] for s in view["stages"]}
        assert (states["ingest"], states["triage"], states["review"]) == ("done", "done", "running")
        assert states["verdict"] == "pending"
        # Triage has been paid for already; the run's total is not written yet.
        assert view["cost_usd"] > 0
        progress = during[0]["progress"]
        assert progress["agents_total"] == len(
            [a for a in during[0]["agents"] if a["status"] != "skipped"]
        )
        assert progress["agents_done"] < progress["agents_total"]
        correctness = next(a for a in during[0]["agents"] if a["slug"] == "correctness")
        assert correctness["status"] == "running"
        assert correctness["latest_activity"] == "waiting for the model"
        assert correctness["model"] == "claude-sonnet-5-5"
        assert correctness["elapsed_seconds"] is not None
        assert correctness["finished_at"] is None

        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert set(run.config["stages"]) == set(STAGES)
            done = run_view(run)
            assert done is not None
            assert {s["state"] for s in done["stages"]} == {"done"}
            assert all(s["finished_at"] for s in done["stages"])
            assert done["progress"] is None
            agents = {a["slug"]: a for a in live_agents(session, run)}
        security = agents["security"]
        assert security["cost_usd"] > 0
        assert security["input_tokens"] > 0
        assert security["output_tokens"] > 0
        assert security["activity"][-1]["text"] == "found 2 findings"
        assert agents["verifier"]["model"] == "claude-opus-5-5"

    def test_stage_states_of_a_failed_run(self, h: Harness) -> None:
        run_id = _queue(h)
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.status, run.stage = RunStatus.FAILED, "plan"
            run.config = {
                **run.config,
                "stages": {"review": {"started_at": "2026-11-21T10:00:00+00:00"}},
            }
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            states = [s["state"] for s in stages_view(run)]
        assert states[:5] == ["done", "done", "done", "failed", "skipped"]

    def test_pr_detail_has_live_agents(self, h: Harness) -> None:
        run_id = _queue(h)
        run_analysis(h.services, run_id)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            pr = session.get(PullRequest, run.pr_id)
            assert pr is not None
            detail = pr_detail(session, pr)
        live = {a["slug"]: a for a in detail["live_agents"]}
        assert {a["slug"] for a in detail["agents"]} == set(live)
        assert live["security"]["status"] == "done"
        assert live["security"]["started_at"] is not None


class TestChangeFeed:
    def test_bumps_at_most_once_per_interval_and_sends_the_held_one(self) -> None:
        feed = ChangeFeed()
        feed.bump_soon("run", interval=0.2)
        assert feed.version == 1
        feed.bump_soon("run", interval=0.2)
        feed.bump_soon("run", interval=0.2)
        assert feed.version == 1
        # Another run is throttled on its own.
        feed.bump_soon("other", interval=0.2)
        assert feed.version == 2
        assert feed.wait_for_change(2, timeout=5) == 3
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and feed.version < 3:  # pragma: no cover - timing
            threading.Event().wait(0.01)
        assert feed.version == 3

    def test_final_bumps_go_through(self) -> None:
        now = [100.0]
        feed = ChangeFeed(clock=lambda: now[0])
        feed.bump_soon("run")
        feed.bump_soon("run", final=True)
        assert feed.version == 2


class TestRunningNow:
    def test_agents_list_marks_running_agents(self, h: Harness, tmp_path: Path) -> None:
        run_id = _queue(h)
        stage_ingest(h.services, run_id)
        stage_triage(h.services, run_id)
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.status = RunStatus.RUNNING
            pr_id = run.pr_id
            row = session.scalar(
                select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "security")
            )
            assert row is not None
            row.status = AgentRunStatus.RUNNING
        static = tmp_path / "dist"
        static.mkdir()
        (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
        config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
        client = TestClient(
            create_app(h.services, config, static_dir=static),
            headers={"x-assay-token": TOKEN, "origin": ORIGIN},
        )
        agents = {a["slug"]: a for a in client.get("/api/agents").json()["agents"]}
        assert agents["security"]["running_on"] == [
            {"pr_id": pr_id, "run_id": run_id, "label": "acme/shop#1", "title": "Sortable orders"}
        ]
        assert agents["correctness"]["running_on"] == []
        assert client.get("/api/agents/security").json()["running_on"][0]["pr_id"] == pr_id
