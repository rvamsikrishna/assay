"""Review improvements: answer repair, the plan for large PRs, second rounds and review effort."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from assay.agent_registry import sync_builtin_agents
from assay.app_settings import save_model_choices, save_review_effort, save_spending
from assay.db.engine import make_engine, make_session_factory, migrate, session_scope
from assay.db.models import (
    Agent,
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    LlmCall,
    RawFinding,
    Verdict,
)
from assay.git.diff_parse import DiffFile, DiffLine, FileStatus, Hunk, LineKind
from assay.github.urls import parse_pr_ref
from assay.llm.claude_code import ClaudeCodeCall, ClaudeCodeResult
from assay.llm.gateway import CLAUDE_CODE_SOURCE, LlmError, LlmGateway, LlmRequest, SystemBlock
from assay.llm.json_repair import (
    close_truncated,
    drop_trailing_commas,
    repair_findings_field,
    repair_object,
)
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.budget import estimate
from assay.pipeline.planning import PLAN_KEY
from assay.pipeline.specialists import new_findings
from assay.review.effort import (
    auto_level,
    deep_review,
    is_large,
    plan_decision,
    risk_signals,
    rounds_for,
)
from assay.review.verdict import AgentFacts, compute_verdict, heading_states
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import (
    NUMBER,
    SQL_QUOTE,
    Harness,
    Scenario,
    agent_slug,
    request_round,
    security_findings,
)
from tests.llm_fake import FakeAnthropic, Reply

FIELDS = frozenset(
    {
        "category",
        "severity",
        "title",
        "why_it_matters",
        "detail",
        "path",
        "side",
        "start_line",
        "end_line",
        "quote",
        "suggested_fix",
        "assumptions",
    }
)


def _finding(
    title: str, *, path: str = "api.py", line: int = 6, quote: str = "x = 1"
) -> dict[str, Any]:
    return {
        "category": "correctness",
        "severity": "medium",
        "title": title,
        "why_it_matters": "It breaks.",
        "detail": "Details.",
        "path": path,
        "side": "RIGHT",
        "start_line": line,
        "end_line": line,
        "quote": quote,
        "suggested_fix": None,
        "assumptions": [],
    }


def _answer(findings: list[dict[str, Any]]) -> dict[str, Any]:
    return {"findings": findings, "files_examined": ["api.py"], "categories_checked": ["security"]}


# --- repair ---------------------------------------------------------------------------------


class TestRepair:
    def test_trailing_commas_outside_strings(self) -> None:
        text = '{"findings": [{"title": "a, }", "path": "x",},], "files_examined": [],}'
        assert drop_trailing_commas(text) == (
            '{"findings": [{"title": "a, }", "path": "x"}], "files_examined": []}'
        )
        repaired = repair_object(text)
        assert repaired is not None
        assert repaired.value["findings"] == [{"title": "a, }", "path": "x"}]
        assert repaired.note == "trailing comma removed"

    def test_code_fence_and_prose_around_the_json(self) -> None:
        body = json.dumps(_answer([_finding("Off by one")]))
        repaired = repair_object(f"```json\n{body}\n```")
        assert repaired is not None
        assert repaired.value["findings"][0]["title"] == "Off by one"
        assert repaired.note == "code fence removed"
        repaired = repair_object(f"Here are my findings:\n{body}\nHope that helps.")
        assert repaired is not None
        assert repaired.note == "text before the JSON removed; text after the JSON removed"

    def test_a_cut_off_answer_keeps_only_its_complete_findings(self) -> None:
        whole = json.dumps(_answer([_finding("First"), _finding("Second"), _finding("Third")]))
        # Cut in the middle of the third finding's detail: an unterminated string.
        cut = whole[: whole.index('"Details."', whole.index("Third")) + 4]
        repaired = repair_object(cut)
        assert repaired is not None
        assert [f["title"] for f in repaired.value["findings"]] == ["First", "Second"]
        assert repaired.note == "cut-off answer closed after 2 complete item(s)"

    def test_a_cut_inside_the_first_finding_recovers_nothing(self) -> None:
        whole = json.dumps(_answer([_finding("Only one")]))
        assert repair_object(whole[: whole.index("Only")]) is None
        assert close_truncated('{"findings": [') is None

    def test_a_cut_in_a_nested_list_keeps_whole_findings_only(self) -> None:
        nested = _finding("Has assumptions")
        nested["assumptions"] = ["callers pass strings", "never null"]
        whole = json.dumps(_answer([_finding("First"), nested]))
        cut = whole[: whole.index("never")]
        repaired = repair_object(cut)
        assert repaired is not None
        assert [f["title"] for f in repaired.value["findings"]] == ["First"]

    def test_broken_beyond_repair(self) -> None:
        assert repair_object("no json here") is None
        assert repair_object('{"findings": [}') is None
        # Valid already: nothing to repair.
        assert repair_object('{"findings": []}') is None

    def test_findings_sent_as_a_json_string(self) -> None:
        items = [_finding("Stringified")]
        data = {**_answer([]), "findings": json.dumps(items)}
        repaired = repair_findings_field(data, FIELDS)
        assert repaired is not None
        assert repaired.value["findings"] == items
        assert repaired.value["files_examined"] == ["api.py"]
        assert repaired.note == "findings sent as a JSON string"
        assert repair_findings_field(_answer(items), FIELDS) is None

    def test_a_string_with_unescaped_quotes_in_prose(self) -> None:
        # The model escaped one level too few: quotes and a backslash inside the detail.
        raw = (
            '[{"title": "Wrong key", "path": "api.py", "start_line": 3, "end_line": 3, '
            '"detail": "reads "sort" from C:\\Users instead", "quote": "a = 1"}]'
        )
        repaired = repair_findings_field({"findings": raw}, FIELDS)
        assert repaired is not None
        assert repaired.value["findings"][0]["detail"] == 'reads "sort" from C:\\Users instead'
        assert repaired.note == "findings sent as a JSON string; escaped 3 character(s)"

    def test_a_string_repair_that_may_cut_a_value_short_is_refused(self) -> None:
        # One quote in prose followed by a comma reads as the end of the string: the detail
        # would be cut, leaving an odd quote in what follows.
        raw = '[{"title": "Odd", "path": "api.py", "detail": "the "x", y" thing"}]'
        assert repair_findings_field({"findings": raw}, FIELDS) is None
        # Fields no finding has mean prose was read as structure.
        unknown = '[{"title": "A", "path": "p", "detail": "say "hi" now", "bogus": 1}]'
        assert repair_findings_field({"findings": unknown}, FIELDS) is None
        assert repair_findings_field({"findings": "not a list"}, FIELDS) is None


@pytest.fixture
def sessions(tmp_path: Path) -> sessionmaker[Session]:
    engine = make_engine(tmp_path / "db.sqlite3")
    migrate(engine)
    return make_session_factory(engine)


def _request(**overrides: Any) -> LlmRequest:
    values: dict[str, Any] = {
        "purpose": "review:security",
        "model": "claude-sonnet-5-5",
        "system": [SystemBlock("pack", cache=True)],
        "user": "Review it.",
        "schema": {"type": "object"},
        "repair": True,
    }
    values.update(overrides)
    return LlmRequest(**values)


class TestGatewayRepair:
    def test_api_answer_with_a_trailing_comma(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic()
        fake.queue.append(Reply(blocks=[("text", '{"findings": [{"title": "a"},],}')]))
        result = LlmGateway(fake.client(), sessions).complete_json(_request())
        assert result.data == {"findings": [{"title": "a"}]}
        assert result.repaired == "trailing comma removed"

    def test_api_answer_cut_off_at_max_tokens(self, sessions: sessionmaker[Session]) -> None:
        whole = json.dumps(_answer([_finding("First"), _finding("Second")]))
        cut = whole[: whole.index("Second") + 3]
        fake = FakeAnthropic()
        fake.queue.append(Reply(blocks=[("text", cut)], stop_reason="max_tokens"))
        result = LlmGateway(fake.client(), sessions).complete_json(_request())
        assert result.data is not None
        assert [f["title"] for f in result.data["findings"]] == ["First"]
        assert result.stop_reason == "max_tokens"
        assert result.repaired == "cut-off answer closed after 1 complete item(s)"

    def test_no_repair_unless_asked(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic()
        fake.queue.append(Reply(blocks=[("text", '{"findings": [],}')]))
        with pytest.raises(LlmError, match="not valid JSON"):
            LlmGateway(fake.client(), sessions).complete_json(_request(repair=False))

    def test_claude_code_without_a_structured_answer(self, sessions: sessionmaker[Session]) -> None:
        def runner(_call: ClaudeCodeCall) -> ClaudeCodeResult:
            return ClaudeCodeResult(
                structured=None,
                text='```json\n{"findings": [{"title": "a"},]}\n```',
                model="claude-sonnet-5-5",
                input_tokens=1,
                output_tokens=1,
                cache_read=0,
                cache_write=0,
                cost_usd=0.0,
                stop_reason="end_turn",
                session_id="s",
            )

        gateway = LlmGateway(
            FakeAnthropic().client(),
            sessions,
            source=lambda: CLAUDE_CODE_SOURCE,
            claude_code=runner,
        )
        result = gateway.complete_json(_request())
        assert result.data == {"findings": [{"title": "a"}]}
        assert result.repaired == "code fence removed; trailing comma removed"
        with pytest.raises(LlmError, match="no structured answer"):
            gateway.complete_json(_request(repair=False))


# --- effort presets -------------------------------------------------------------------------


def _file(path: str, lines: int) -> DiffFile:
    added = [DiffLine(LineKind.ADD, f"line {n}", None, n) for n in range(1, lines + 1)]
    return DiffFile(
        old_path=path,
        new_path=path,
        status=FileStatus.MODIFIED,
        hunks=[Hunk(0, 0, 1, lines, "", added)],
    )


def _code(path: str, texts: list[str]) -> DiffFile:
    added = [DiffLine(LineKind.ADD, text, None, n) for n, text in enumerate(texts, start=1)]
    return DiffFile(
        old_path=path,
        new_path=path,
        status=FileStatus.MODIFIED,
        hunks=[Hunk(0, 0, 1, len(texts), "", added)],
    )


RISKY_LINES = [
    "with db.transaction():",
    "    row = repo.lock_for_update(order_id)",
    "    refund = Refund(amount=row.amount)",
    "    db.transaction_log(refund)",
    "    lock.release()",
    "    payments.refund(refund)",
]


class TestEffort:
    def test_thresholds(self) -> None:
        assert not is_large([])
        assert not is_large([_file("a.py", 49)])
        assert is_large([_file("a.py", 50)])
        # 100 lines over two or more files, none of them 50.
        assert is_large([_file("a.py", 49), _file("b.py", 49), _file("c.py", 2)])
        assert not is_large([_file("a.py", 49), _file("b.py", 49)])

    def test_auto_picks_a_level_for_each_pr(self) -> None:
        assert auto_level([], []) == ("low", "nothing reviewable changed")
        docs = [_file("README.md", 300), _file("docs/guide.rst", 40)]
        assert auto_level(docs, []) == ("low", "only documentation changed")
        assert auto_level([_file("a.py", 30), _file("b.py", 20)], []) == (
            "low",
            "a small change (50 lines) to no sensitive area",
        )
        assert auto_level([_file("a.py", 51)], []) == (
            "medium",
            "it changes 51 lines and touches no sensitive area",
        )
        # Small enough to check closely, in a sensitive area: everything the review can give.
        assert auto_level([_file("auth/login.py", 400)], ["auth"]) == (
            "high",
            "it changes 400 lines and touches auth",
        )
        assert auto_level([_file("auth/login.py", 401)], ["auth", "auth", "ci"]) == (
            "medium",
            "it touches auth, ci but changes 401 lines, too many for high",
        )

    def test_risk_signals_need_two_lines_each(self) -> None:
        files = [_code("refunds.py", RISKY_LINES)]
        # transactions: 2 lines, money: 2 ("amount", "payments"), locking: only lock.release()
        # counts once, as lock_for_update is one word.
        assert risk_signals(files) == ["transactions", "money"]
        assert risk_signals([_code("a.py", ["retry()", "token = 1"])]) == []

    def test_a_small_risky_change_gets_a_close_look(self) -> None:
        files = [_code("refunds.py", RISKY_LINES)]
        assert auto_level(files, []) == (
            "high",
            "it changes 6 lines and involves transactions, money",
        )

    def test_deep_review_for_risky_prs_only(self) -> None:
        risky = [_code("refunds.py", RISKY_LINES)]
        plain = [_file("a.py", 300)]
        assert deep_review("medium", risky, []) == "its changes involve transactions, money"
        assert deep_review("high", plain, ["auth", "ci"]) == "it touches auth"
        # CI or dependency files alone are not a reason for a stronger model.
        assert deep_review("medium", plain, ["ci", "dependencies"]) is None
        # At low effort every reviewer is asked together, on one model.
        assert deep_review("low", risky, ["auth"]) is None

    def test_plan_by_level(self) -> None:
        small, large = [_file("a.py", 10)], [_file("a.py", 80)]
        assert plan_decision("low", large) == (False, "review effort is low, which writes no plan")
        assert plan_decision("medium", small) == (
            False,
            "the change is below the size threshold for a plan",
        )
        assert plan_decision("medium", large) == (True, "the change is above the size threshold")
        assert plan_decision("high", small) == (True, "review effort is high, which plans every PR")
        assert plan_decision("high", []) == (False, "nothing reviewable changed")

    def test_rounds_by_level(self) -> None:
        assert [rounds_for("low", s) for s in ("security", "testing")] == [1, 1]
        assert [rounds_for("medium", s) for s in ("security", "correctness", "testing")] == [
            2,
            2,
            1,
        ]
        assert [rounds_for("high", s) for s in ("security", "testing")] == [2, 2]
        # An unknown level is the default, medium.
        assert rounds_for(None, "security") == 2

    def test_estimate_counts_the_plan_and_second_rounds(self) -> None:
        def usd(**extra: Any) -> float:
            return estimate(
                350_000,
                9,
                specialist_model="claude-sonnet-5-5",
                verifier_model="claude-opus-5-5",
                small_model="claude-haiku-5-5",
                max_verifications=10,
                **extra,
            ).usd

        low = usd()
        medium = usd(plan=True, second_rounds=2)
        high = usd(plan=True, second_rounds=9)
        assert low < medium < high
        guess = estimate(
            350_000,
            9,
            specialist_model="claude-sonnet-5-5",
            verifier_model="claude-opus-5-5",
            small_model="claude-haiku-5-5",
            max_verifications=10,
            plan=True,
            second_rounds=2,
        )
        assert guess.to_json()["plan"] is True
        assert guess.to_json()["second_rounds"] == 2


class TestNewFindings:
    def test_same_quote_or_title_in_the_same_file_is_not_new(self) -> None:
        earlier = [_finding("SQL injection", quote=SQL_QUOTE)]
        later = [
            _finding("Injection via sort", quote="  " + SQL_QUOTE.replace(" ", "  ")),
            _finding("sql INJECTION", quote="other()"),
            _finding("SQL injection", path="other.py", quote="other()"),
            _finding("Missing check", quote="check()"),
            _finding("Missing check", quote="check()"),
        ]
        fresh = new_findings(earlier, later)
        assert [(f["path"], f["title"]) for f in fresh] == [
            ("other.py", "SQL injection"),
            ("api.py", "Missing check"),
        ]


# --- in a full analysis ---------------------------------------------------------------------


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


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


def _titles(h: Harness, agent_run_id: int) -> list[str]:
    with h.sessions() as session:
        payloads = session.scalars(
            select(RawFinding.payload).where(RawFinding.agent_run_id == agent_run_id)
        )
        return [str(p.get("title")) for p in payloads]


def _activity(row: AgentRun) -> list[str]:
    return [line["text"] for line in row.activity]


def _second_rounds(h: Harness) -> dict[str, dict[str, Any]]:
    return h.agent_requests(round_number=2)


def _plan_requests(h: Harness) -> list[dict[str, Any]]:
    return [
        r
        for r in h.anthropic.requests
        if "risks"
        in r.get("output_config", {}).get("format", {}).get("schema", {}).get("properties", {})
    ]


BIG_FILE = "".join(f"def handler_{n}(request):\n    return {n}\n\n" for n in range(25))


class TestSecondRound:
    def test_medium_gives_security_and_correctness_a_second_round(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(effort="medium"))
        run_id = _analyse(h)
        second = _second_rounds(h)
        assert set(second) == {"security", "correctness"}
        raised = second["security"]["messages"][0]["content"]
        assert "<already_raised>" in raised
        assert "SQL injection through sort" in raised
        # The same cached pack as the first round.
        assert second["security"]["system"][0] == h.agent_requests()["security"]["system"][0]
        rows = _rows(h, run_id)
        security = rows["security"]
        # The fake repeats its first answer, so the second round adds nothing.
        assert len(_titles(h, security.id)) == 2
        assert _activity(security)[-3:] == [
            "round 2: looking for missed issues",
            "round 2 found nothing new",
            "found 2 findings",
        ]
        assert not any("round 2" in t for t in _activity(rows["maintainability"]))
        run = _run(h, run_id)
        assert run.config["review_effort"] == "medium"
        assert run.config["later_rounds_added"] == {"security": 0, "correctness": 0}
        # A small PR: no plan at medium.
        assert run.config[PLAN_KEY] == {
            "level": "medium",
            "written": False,
            "reason": "the change is below the size threshold for a plan",
        }
        assert _plan_requests(h) == []

    def test_new_findings_join_and_repeats_are_dropped(self, tmp_path: Path) -> None:
        repeat = {**security_findings()[0], "title": "Injection through the sort value"}
        missed = {
            **security_findings()[0],
            "title": "Sort value is logged unmasked",
            "start_line": 5,
            "end_line": 5,
            "quote": 'sort = request.args["sort"]',
        }
        h = Harness(
            tmp_path,
            Scenario(
                effort="medium",
                round_two_replies={"security": Reply.json(_answer([repeat, missed]))},
            ),
        )
        run_id = _analyse(h)
        security = _rows(h, run_id)["security"]
        assert sorted(_titles(h, security.id)) == [
            "Hard-coded GitHub token",
            "SQL injection through sort",
            "Sort value is logged unmasked",
        ]
        assert "round 2 found 1 more" in _activity(security)
        assert _activity(security)[-1] == "found 3 findings"
        with h.sessions() as session:
            calls = session.scalars(
                select(LlmCall).where(LlmCall.purpose == "review:security:round2")
            ).all()
            assert [c.agent_run_id for c in calls] == [security.id]
            assert security.cost_usd == pytest.approx(
                sum(
                    c.cost_usd
                    for c in session.scalars(
                        select(LlmCall).where(LlmCall.agent_run_id == security.id)
                    )
                )
            )
        assert _run(h, run_id).config["later_rounds_added"]["security"] == 1

    def test_a_failed_second_round_keeps_the_first(self, tmp_path: Path) -> None:
        h = Harness(
            tmp_path,
            Scenario(
                effort="medium",
                round_two_replies={"security": Reply.error(400, "invalid_request_error")},
            ),
        )
        run_id = _analyse(h)
        security = _rows(h, run_id)["security"]
        assert security.status.value == "done"
        assert len(_titles(h, security.id)) == 2
        assert security.error == "round 2 failed"
        assert any(t.startswith("round 2 failed: ") for t in _activity(security))

    def test_no_second_round_past_the_spending_cap(self, tmp_path: Path) -> None:
        # Each first round costs more than the cap, so no second round starts.
        costly = Reply.json(_answer(security_findings()), output_tokens=400_000)
        h = Harness(
            tmp_path,
            Scenario(effort="medium", agent_replies={"security": costly, "correctness": costly}),
        )
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run = queue_analysis(session, h.services, pr)
            run.config = {**run.config, "cost_cap": 1.0, "ask_above": None}
            run_id = run.id
        run_analysis(h.services, run_id)
        assert _second_rounds(h) == {}
        note = "round 2 not run: the spending cap for this analysis was reached"
        rows = _rows(h, run_id)
        # Security goes first; correctness may start after the cap is reached and not run.
        assert rows["security"].status.value == "done"
        for slug in ("security", "correctness"):
            row = rows[slug]
            if row.status.value == "done":
                assert row.error == note
                assert note in _activity(row)
            else:
                assert row.status.value == "skipped"

    def test_low_is_one_round(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _analyse(h)
        assert _second_rounds(h) == {}
        assert "later_rounds_added" not in _run(h, run_id).config


class TestPlan:
    def test_high_plans_once_and_every_agent_reads_the_same_plan(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(effort="high"))
        run_id = _analyse(h)
        plans = _plan_requests(h)
        assert len(plans) == 1
        first_round = h.agent_requests()
        assert set(first_round) >= {"security", "correctness", "maintainability"}
        plan_blocks = {r["system"][1]["text"] for r in first_round.values()}
        assert len(plan_blocks) == 1
        (plan_block,) = plan_blocks
        assert plan_block.startswith("<review_plan>")
        assert "a guide, not a limit: review every file" in plan_block
        assert "- api.py (medium): check the change in api.py" in plan_block
        assert "invented.py" not in plan_block
        # The plan sends the pack exactly as the agents do, so it writes their cache entry.
        packs = {r["system"][0]["text"] for r in [*first_round.values(), plans[0]]}
        assert len(packs) == 1
        assert plans[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
        # The plan comes before every agent request.
        order = [i for i, r in enumerate(h.anthropic.requests) if agent_slug(r) is not None]
        assert h.anthropic.requests.index(plans[0]) < min(order)
        # High: every agent that ran gets a second round, with the plan too.
        second = _second_rounds(h)
        assert set(second) == set(first_round)
        assert all(r["system"][1]["text"] == plan_block for r in second.values())
        run = _run(h, run_id)
        assert run.config[PLAN_KEY]["written"] is True
        assert run.config[PLAN_KEY]["reason"] == "review effort is high, which plans every PR"
        assert [r["path"] for r in run.config[PLAN_KEY]["risks"]] == ["api.py", "config.py"]
        assert run.config["stages"]["plan"]["finished_at"]
        with h.sessions() as session:
            purposes = list(
                session.scalars(select(LlmCall.purpose).where(LlmCall.run_id == run_id))
            )
        assert purposes.count("plan") == 1

    def test_medium_plans_a_large_change(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(effort="medium", head_files={"handlers.py": BIG_FILE}))
        run_id = _analyse(h)
        assert len(_plan_requests(h)) == 1
        assert (
            _run(h, run_id).config[PLAN_KEY]["reason"] == "the change is above the size threshold"
        )
        assert all(
            r["system"][1]["text"].startswith("<review_plan>") for r in h.agent_requests().values()
        )

    def test_a_failed_plan_lets_the_review_go_on(self, tmp_path: Path) -> None:
        h = Harness(
            tmp_path,
            Scenario(effort="high", plan_reply=Reply.error(400, "invalid_request_error")),
        )
        run_id = _analyse(h)
        plan = _run(h, run_id).config[PLAN_KEY]
        assert plan["written"] is False
        assert plan["reason"].startswith("the plan failed: ")
        assert all("(agent `" in r["system"][1]["text"] for r in h.agent_requests().values())

    def test_no_new_plan_when_nothing_reviewable_changed(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(effort="high"))
        _analyse(h)
        before = len(h.anthropic.requests)
        h.remote.checkout("feature")
        h.remote.write("package-lock.json", '{"lockfileVersion": 3}\n')
        sha = h.remote.commit("lock only")
        h.remote.checkout("main")
        h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
        h.pull.head_sha = sha
        second = _analyse(h)
        later = h.anthropic.requests[before:]
        assert not any(agent_slug(r) is not None for r in later)
        assert not any(r in _plan_requests(h) for r in later)
        assert _run(h, second).config[PLAN_KEY]["reason"] == "nothing reviewable changed"
        assert all(request_round(r) == 1 for r in later if "messages" in r)


class TestRepairInAnalysis:
    def test_a_repaired_answer_is_counted(self, tmp_path: Path) -> None:
        body = json.dumps(_answer(security_findings()))
        # A trailing comma before the closing brace.
        text = body[:-1] + ",}"
        h = Harness(
            tmp_path,
            Scenario(agent_replies={"security": Reply(blocks=[("text", text)])}),
        )
        run_id = _analyse(h)
        security = _rows(h, run_id)["security"]
        assert security.status.value == "done"
        assert len(_titles(h, security.id)) == 2
        assert security.error == "1 batch repaired"
        assert _activity(security)[-1] == "found 2 findings; 1 batch repaired"
        assert "repaired the answer: trailing comma removed" in _activity(security)
        assert _run(h, run_id).config["repaired_batches"] == {"security": 1}


# --- the setting ----------------------------------------------------------------------------


def _client(h: Harness) -> TestClient:
    config = SecurityConfig("t", frozenset({"testserver"}), frozenset({"http://testserver"}))
    return TestClient(
        create_app(h.services, config),
        headers={"x-assay-token": "t", "origin": "http://testserver"},
    )


class TestSetting:
    def test_per_repository_effort(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(effort="medium"))
        client = _client(h)
        with session_scope(h.sessions) as session:
            repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
        detail = client.get(f"/api/repos/{repo_id}").json()
        assert detail["effort"] == "medium"
        assert [level["name"] for level in detail["effort_levels"]] == [
            "low",
            "medium",
            "high",
            "auto",
        ]
        assert "Costs the most" in detail["effort_levels"][2]["description"]
        saved = client.put(f"/api/repos/{repo_id}", json={"effort": "high"})
        assert saved.status_code == 200
        assert saved.json()["effort"] == "high"
        assert client.get(f"/api/repos/{repo_id}").json()["effort"] == "high"
        refused = client.put(f"/api/repos/{repo_id}", json={"effort": "extreme"})
        assert refused.status_code == 422
        # The run keeps the effort it was queued with.
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run = queue_analysis(session, h.services, pr)
            assert run.config["review_effort"] == "high"

    def test_auto_chooses_from_the_pr_and_says_why(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        with session_scope(h.sessions) as session:
            repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
            save_review_effort(session, repo_id, "auto")
        run = _run(h, _analyse(h))
        # The run keeps "auto"; the level comes from its changes, the same every time.
        assert run.config["review_effort"] == "auto"
        plan = run.config[PLAN_KEY]
        assert plan["level"] == "low"
        assert plan["auto"].startswith("a small change (")
        assert plan["auto"].endswith(" lines) to no sensitive area")
        client = _client(h)
        assert client.get(f"/api/repos/{repo_id}").json()["effort"] == "auto"

    def test_auto_reviews_a_risky_pr_s_security_and_correctness_on_the_deep_model(
        self, tmp_path: Path
    ) -> None:
        h = Harness(tmp_path, Scenario(head_files={"refunds.py": "\n".join(RISKY_LINES) + "\n"}))
        with session_scope(h.sessions) as session:
            repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
            save_review_effort(session, repo_id, "auto")
            # Auto reviews this small risky PR at high effort: above the default ask-above.
            save_spending(session, 10.0, 10.0)
            # The deep model is the reviewers' own unless chosen.
            save_model_choices(session, {"deep": "claude-opus-5-5"})
            sync_builtin_agents(session)
            agents = {a.slug: a for a in session.scalars(select(Agent))}
            # An agent with a model of its own keeps it.
            agents["correctness"].model_override = "claude-sonnet-5"
        run = _run(h, _analyse(h))
        plan = run.config[PLAN_KEY]
        assert plan["deep"] == {
            "model": "claude-opus-5-5",
            "agents": ["security", "correctness"],
            "reason": "its changes involve transactions, money",
        }
        requests = h.agent_requests()
        assert requests["security"]["model"] == "claude-opus-5-5"
        assert requests["correctness"]["model"] == "claude-sonnet-5"
        assert requests["maintainability"]["model"] == "claude-sonnet-5-5"
        # The estimate priced security on the deep model too.
        assert run.config["estimate"]["usd"] > 0

    def test_a_plain_pr_under_auto_keeps_the_reviewers_model(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        with session_scope(h.sessions) as session:
            repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
            save_review_effort(session, repo_id, "auto")
        run = _run(h, _analyse(h))
        assert "deep" not in run.config[PLAN_KEY]
        assert h.agent_requests()["security"]["model"] == "claude-sonnet-5-5"

    def test_the_estimate_counts_the_effort(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        with session_scope(h.sessions) as session:
            repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
            save_review_effort(session, repo_id, "high")
            save_spending(session, 3.0, 0.0)
        run_id = _analyse(h)
        guess = _run(h, run_id).config["estimate"]
        assert guess["plan"] is True
        # Every agent that could run, except none here is PR-Agent.
        assert guess["second_rounds"] == guess["agents"]
        # The harness default is low: no plan, no second rounds, a lower estimate.
        h2 = Harness(tmp_path / "again")
        with session_scope(h2.sessions) as session:
            save_spending(session, 3.0, 0.0)
        low = _run(h2, _analyse(h2)).config["estimate"]
        assert (low["plan"], low["second_rounds"]) == (False, 0)
        assert low["usd"] < guess["usd"]


class TestCutOff:
    def test_a_cut_off_answer_makes_the_agent_partial(self, tmp_path: Path) -> None:
        whole = json.dumps(_answer(security_findings()))
        cut = whole[: whole.index("Hard-coded")]
        h = Harness(
            tmp_path,
            Scenario(
                effort="medium",
                agent_replies={"security": Reply(blocks=[("text", cut)], stop_reason="max_tokens")},
            ),
        )
        run_id = _analyse(h)
        rows = _rows(h, run_id)
        security = rows["security"]
        note = "answer was cut off; kept 1 complete finding"
        assert security.status.value == "partial"
        assert security.error == note
        assert _titles(h, security.id) == ["SQL injection through sort"]
        # The cut lost the headings it assessed, which come after the findings.
        assert security.categories_checked == ["security"]
        assert note in _activity(security)
        assert _activity(security)[-1] == f"found 1 finding; {note}"
        # Another round would hit the same limit; correctness still gets its second round.
        assert set(_second_rounds(h)) == {"correctness"}
        assert "repaired_batches" not in _run(h, run_id).config
        pr_id = _run(h, run_id).pr_id
        detail = _client(h).get(f"/api/prs/{pr_id}").json()
        headings = {x["slug"]: x for x in detail["headings"]}
        # Its finding still counts; the heading says it was only partly checked.
        assert headings["security"]["state"] == "findings"
        assert headings["security"]["reason"] == "partly checked"

    def test_a_partial_required_check_says_why_in_the_verdict(self) -> None:
        security = AgentFacts(
            slug="security",
            required=True,
            status=AgentRunStatus.PARTIAL,
            categories=["security"],
            categories_checked=["security"],
            error="answer was cut off; kept 2 complete findings",
        )
        clean = AgentFacts(
            slug="correctness",
            required=True,
            status=AgentRunStatus.DONE,
            categories=["correctness"],
            categories_checked=["correctness"],
        )
        verdict, reasons = compute_verdict([], [security, clean])
        assert verdict is Verdict.CAREFUL_LOOK
        assert reasons == [
            "required check 'security' partial: answer was cut off; kept 2 complete findings"
        ]
        states = heading_states([], [security, clean])
        assert states["security"].state == "partial"
        assert states["correctness"].state == "clean"
        # Without a note, as for a pack over the size budget, the reason is as before.
        bare = AgentFacts(
            slug="security",
            required=True,
            status=AgentRunStatus.PARTIAL,
            categories=["security"],
            categories_checked=["security"],
        )
        assert compute_verdict([], [bare, clean])[1] == ["required check 'security' partial"]


class TestPlanView:
    def test_the_pr_page_gets_the_plan(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(effort="high"))
        run_id = _analyse(h)
        detail = _client(h).get(f"/api/prs/{_run(h, run_id).pr_id}").json()
        assert detail["review_plan"] == {
            "written": True,
            "level": "high",
            "auto": "",
            "deep": None,
            "reason": "review effort is high, which plans every PR",
            "summary": "The risk is in the query.",
            "risks": [
                {"path": "api.py", "risk": "check the change in api.py", "severity": "medium"},
                {
                    "path": "config.py",
                    "risk": "check the change in config.py",
                    "severity": "medium",
                },
            ],
        }

    def test_or_why_there_is_none(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _analyse(h)
        detail = _client(h).get(f"/api/prs/{_run(h, run_id).pr_id}").json()
        assert detail["review_plan"] == {
            "written": False,
            "level": "low",
            "auto": "",
            "deep": None,
            "reason": "review effort is low, which writes no plan",
            "summary": "",
            "risks": [],
        }
