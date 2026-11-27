"""Agents asked together in one call at low and medium review effort (review.effort)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select

from assay.agent_registry import AgentConfig, load_agents
from assay.app_settings import save_model_choices
from assay.db.engine import session_scope
from assay.db.models import AgentRun, AgentRunStatus, LlmCall, RawFinding, Repo
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.specialists import (
    COMBINED_MAX_FINDINGS,
    combined_system,
    joins_combined,
    review_calls,
)
from assay.review.prompts import COMBINED_OTHERS
from assay.review.strictness import LEVELS, reviewer_note
from tests.harness import Harness, Scenario, agent_slug, combined_slugs


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _rows(h: Harness, run_id: int) -> dict[str, AgentRun]:
    with h.sessions() as session:
        rows = session.scalars(select(AgentRun).where(AgentRun.run_id == run_id)).all()
        for row in rows:
            session.expunge(row)
        return {row.agent_slug: row for row in rows}


def _raw(h: Harness, row: AgentRun) -> list[dict[str, Any]]:
    with h.sessions() as session:
        return list(
            session.scalars(select(RawFinding.payload).where(RawFinding.agent_run_id == row.id))
        )


def _reviews(h: Harness) -> list[dict[str, Any]]:
    return [r for r in h.anthropic.requests if "findings" in str(r.get("output_config"))]


def _agents(h: Harness) -> dict[str, AgentConfig]:
    with h.sessions() as session:
        return {a.slug: a for a in load_agents(session)}


class TestCalls:
    def test_medium_keeps_security_and_correctness_on_their_own(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(combine=True, effort="medium"))
        run_id = _analyse(h)
        singles = {agent_slug(r) for r in _reviews(h)} - {None}
        assert singles == {"security", "correctness", "database"}
        (combined,) = [combined_slugs(r) for r in _reviews(h) if combined_slugs(r)]
        assert set(combined) == {"api", "testing", "maintainability"}
        rows = _rows(h, run_id)
        for slug in combined:
            row = rows[slug]
            assert row.status is AgentRunStatus.DONE
            others = ", ".join(s for s in combined if s != slug)
            assert row.selection_reason.endswith(f"; asked together with {others}")
            assert row.categories_checked == list(_agents(h)[slug].categories)
        with h.sessions() as session:
            call = session.scalars(
                select(LlmCall).where(LlmCall.purpose == "review:combined")
            ).one()
            # Linked to the first agent asked; its cost shared out between them.
            assert call.agent_run_id == rows[combined[0]].id
        # The combined role's model, Sonnet unless chosen, not the agents' own.
        assert {r["model"] for r in _reviews(h) if combined_slugs(r)} == {"claude-sonnet-5-5"}

    def test_low_asks_every_agent_at_once(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(combine=True, effort="low"))
        run_id = _analyse(h)
        singles = {agent_slug(r) for r in _reviews(h)} - {None}
        # The database agent reads the schema, which only it is given: it stays on its own.
        assert singles == {"database"}
        (combined,) = [combined_slugs(r) for r in _reviews(h) if combined_slugs(r)]
        assert {"security", "correctness"} <= set(combined)
        rows = _rows(h, run_id)
        agents = _agents(h)
        covered = {c for slug in combined for c in agents[slug].categories}
        # Each finding goes to the agent whose heading it falls under; one under a heading no
        # agent asked covers goes to the first agent asked.
        for slug in combined:
            for finding in _raw(h, rows[slug]):
                category = finding["category"]
                assert category in agents[slug].categories or (
                    category not in covered and slug == combined[0]
                )
        assert "security" in {f["category"] for f in _raw(h, rows["security"])}

    def test_high_asks_each_agent_on_its_own(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(combine=True, effort="high"))
        _analyse(h)
        assert not any(combined_slugs(r) for r in _reviews(h))

    def test_the_combined_model_is_a_role_of_its_own(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(combine=True, effort="medium"))
        with session_scope(h.sessions) as session:
            save_model_choices(session, {"combined": "claude-opus-5-5"})
        _analyse(h)
        assert {r["model"] for r in _reviews(h) if combined_slugs(r)} == {"claude-opus-5-5"}

    def test_a_failed_combined_call_fails_each_agent_it_asked(self, tmp_path: Path) -> None:
        from tests.llm_fake import Reply  # noqa: PLC0415 - only this test scripts an error

        scenario = Scenario(
            combine=True, effort="medium", combined_reply=Reply.error(500, "api_error")
        )
        h = Harness(tmp_path, scenario)
        rows = _rows(h, _analyse(h))
        for slug in ("api", "testing", "maintainability"):
            assert rows[slug].status is AgentRunStatus.FAILED
            assert (rows[slug].error or "").startswith("review:combined: ")
        assert rows["security"].status is AgentRunStatus.DONE


class TestPieces:
    def test_who_joins(self, tmp_path: Path) -> None:
        agents = _agents(Harness(tmp_path))
        assert joins_combined(agents["design"], "optional")
        assert not joins_combined(agents["security"], "optional")
        assert joins_combined(agents["security"], "all")
        assert not joins_combined(agents["design"], "none")
        # Agents with inputs of their own are asked on their own.
        assert not joins_combined(agents["database"], "all")
        assert not joins_combined(agents["contract"], "all")

    def test_calls_counted_for_the_estimate(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(combine=True))
        agents = _agents(h)
        some = [agents[s] for s in ("security", "correctness", "design", "testing", "database")]
        assert review_calls(h.services, "high", some) == 5
        # Security, correctness and database on their own; design and testing together.
        assert review_calls(h.services, "medium", some) == 4
        assert review_calls(h.services, "low", some) == 2
        assert review_calls(h.services, "medium", some[:3]) == 3

    def test_the_combined_instructions(self, tmp_path: Path) -> None:
        agents = _agents(Harness(tmp_path))
        text = combined_system([agents["design"], agents["ui"]])
        name = agents["design"].name
        assert f'<focus reviewer="{name}" agent="design" headings="design">' in text
        assert 'agent="ui" headings="design, maintainability"' in text
        assert COMBINED_OTHERS.strip() in text
        assert f"Report at most {COMBINED_MAX_FINDINGS} findings" in text
        both = combined_system([agents["security"], agents["correctness"], agents["design"]])
        assert COMBINED_OTHERS.strip() not in both

    def test_a_finding_goes_to_the_most_specific_agent(self, tmp_path: Path) -> None:
        # ui covers design and maintainability, which design and maintainability each cover
        # alone: their findings go to them.
        h = Harness(tmp_path, Scenario(combine=True, effort="medium", triage_runs=("design", "ui")))
        rows = _rows(h, _analyse(h))
        design = _raw(h, rows["design"])
        assert all(f["category"] == "design" for f in design)
        assert _raw(h, rows["ui"]) == []


class TestLimits:
    def test_reviewers_are_told_what_the_strictness_leaves_out(self) -> None:
        assert reviewer_note(LEVELS["strict"]) == ""
        assert "nits" in reviewer_note(LEVELS["standard"])
        assert "medium severity or above" in reviewer_note(LEVELS["relaxed"])

    def test_the_note_reaches_the_reviewers(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        with session_scope(h.sessions) as session:
            get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            repo = session.scalars(select(Repo)).one()
            repo.strictness = "standard"
        _analyse(h)
        request = h.agent_requests()["security"]
        texts = [block["text"] for block in request["system"]]
        assert reviewer_note(LEVELS["standard"]) in texts
        assert any("Report at most 8 findings" in t for t in texts)
