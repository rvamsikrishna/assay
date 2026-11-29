"""Phase 3 step 2: the verification pass."""

from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from assay.app_settings import save_model_choices, save_spending
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    AnchorStatus,
    ConfidenceTier,
    Finding,
    FindingState,
    LlmCall,
    PullRequest,
    Severity,
    Verdict,
)
from assay.github.urls import parse_pr_ref
from assay.llm.claude_code import ClaudeCode, ClaudeCodeCall, ClaudeCodeResult
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.verify import (
    ADVISOR_NOTE,
    BATCH_MAX,
    VERIFIER_VERSION,
    choose,
    needs_verification,
    parse_outcome,
    stage_verify,
)
from assay.review.prompts import VERIFIER
from assay.review.schema import SHARED_PACK_SCHEMA, VERIFICATION_SCHEMA
from tests.harness import (
    MERGED_SQL_TITLE,
    SORT_QUOTE,
    SQL_QUOTE,
    Harness,
    Scenario,
    review_findings,
)
from tests.llm_fake import Reply
from tests.test_claude_code import HarnessRunner, _gateway

KEY_ERROR = "Missing sort parameter raises KeyError"
# Reasoning and evidence first, the decision last.
SCHEMA_ORDER = ["notes", "evidence", "protected_subject", "status", "severity"]


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _findings(h: Harness, run_id: int) -> dict[str, Finding]:
    with h.sessions() as session:
        rows = session.scalars(select(Finding).where(Finding.run_id == run_id))
        return {f.title: f for f in rows}


def _verifier_run(h: Harness, run_id: int) -> AgentRun:
    with h.sessions() as session:
        agent = session.scalar(
            select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "verifier")
        )
        assert agent is not None
        return agent


def _without_spending_limit(h: Harness) -> Harness:
    """Each fake Claude Code run costs $0.25, which reaches the default cap before the end."""
    with session_scope(h.sessions) as session:
        save_spending(session, 100.0, 100.0)
    return h


def _evidence(quote: str, line: int) -> list[dict[str, Any]]:
    return [
        {"path": "api.py", "version": "head", "start_line": line, "end_line": line, "quote": quote}
    ]


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


class TestVerification:
    def test_confirmed_and_plausible(self, h: Harness) -> None:
        run_id = _analyse(h)
        findings = _findings(h, run_id)
        sql = findings[MERGED_SQL_TITLE]
        assert sql.confidence_tier is ConfidenceTier.CONFIRMED
        assert sql.confidence_basis == (
            "verifier confirmed it and quoted evidence at api.py:6-6; "
            "raised independently by 2 checks (security, correctness)"
        )
        assert sql.verification == {
            "status": "confirmed",
            "notes": "The sort value is interpolated with no allow-list.",
            "evidence": [
                {
                    "path": "api.py",
                    "version": "head",
                    "start_line": 6,
                    "end_line": 6,
                    "quote": SQL_QUOTE,
                }
            ],
            "original_severity": "high",
            "model": "claude-opus-5-5",
            # Screened first: a concrete defect of high severity gets the tool-using check.
            "screen": {
                "route": "tools",
                "reason": "scripted",
                "pre_existing": False,
                "opinion_only": False,
                "needs_unshown_input": False,
                "concrete_defect": True,
            },
        }
        key_error = findings[KEY_ERROR]
        assert key_error.confidence_tier is ConfidenceTier.LIKELY
        assert key_error.verification["status"] == "plausible"
        # A medium finding: checked with the others of its kind in one call, without tools.
        assert key_error.verification["method"] == "together"
        assert key_error.confidence_basis.startswith("verifier found it plausible")

        # Deterministic, unanchored and low findings are not sent to the verifier.
        secret = findings["GitHub token committed in config.py"]
        assert secret.verification == {"status": "deterministic"}
        assert findings["Invented problem"].verification == {"status": "not_run"}

        agent = _verifier_run(h, run_id)
        assert (agent.status, agent.required, agent.categories) == (AgentRunStatus.DONE, False, [])
        assert agent.selection_reason == (
            "checks findings of medium severity or above: 1 confirmed, 1 plausible"
        )
        with h.sessions() as session:
            calls = list(session.scalars(select(LlmCall).where(LlmCall.purpose == "verify")))
            (together,) = session.scalars(
                select(LlmCall).where(LlmCall.purpose == "verify:batch")
            ).all()
        # The high finding read the code with the tools (two turns); the medium one was checked
        # together, in one call.
        assert len(calls) == 2
        assert {c.agent_run_id for c in [*calls, together]} == {agent.id}
        assert {c.model for c in calls} == {"claude-opus-5-5"}
        assert agent.cost_usd == pytest.approx(sum(c.cost_usd for c in [*calls, together]))

    def test_the_request(self, h: Harness) -> None:
        _analyse(h)
        verify = [
            r
            for r in h.anthropic.requests
            if "tools" in r and r["system"][1]["text"].startswith("You check one finding")
        ]
        first = verify[0]
        assert first["model"] == "claude-opus-5-5"
        # A pack of the finding's file only: its diff and code, the other files listed, no
        # call sites. The checker reads anything else with its tools.
        narrow = first["system"][0]["text"]
        reviewers = h.agent_requests()["security"]["system"][0]["text"]
        assert narrow != reviewers
        assert "### api.py (modified" in narrow
        assert "\n<call_sites>\n" not in narrow
        assert "\n<call_sites>\n" in reviewers
        assert first["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert first["system"][1]["text"].strip() == VERIFIER.strip()
        assert first["output_config"]["format"]["schema"]["properties"]["status"]["enum"] == [
            "confirmed",
            "plausible",
            "refuted",
        ]
        # The reasoning is written before the decision, so the decision follows from it.
        assert list(first["output_config"]["format"]["schema"]["properties"]) == SCHEMA_ORDER
        assert {t["name"] for t in first["tools"]} == {"read_file", "search_code", "list_files"}
        assert "Finding to check (JSON):" in first["messages"][0]["content"]
        # The sentence writer is given the verdict as the reviewer reads it, not an enum value.
        verdict = next(
            r
            for r in h.anthropic.requests
            if "tools" not in r
            and list(r["output_config"]["format"]["schema"]["properties"]) == ["reason"]
        )
        assert '"verdict": "Needs changes"' in verdict["messages"][0]["content"]
        # The follow-up turn carries the tool result back.
        follow_up = next(r["messages"] for r in verify if len(r["messages"]) == 3)
        assert follow_up[-1]["content"][0]["type"] == "tool_result"

    def test_refuted_with_evidence_is_rejected_and_ignored_by_the_verdict(
        self, tmp_path: Path
    ) -> None:
        refuted = {"status": "refuted", "evidence": _evidence(SQL_QUOTE, 6), "notes": "Guarded."}
        h = Harness(tmp_path, Scenario(with_secret=False, verifications={"SQL": refuted}))
        run_id = _analyse(h)
        sql = _findings(h, run_id)[MERGED_SQL_TITLE]
        assert sql.state is FindingState.REJECTED
        assert sql.confidence_basis.startswith("verifier refuted it, citing api.py:6-6")
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            pr = session.get(PullRequest, run.pr_id)
            assert pr is not None
            # The rejected injection no longer counts. What is left: the plausible medium, and
            # the security agent's claim about a token that is not in this PR (unanchored).
            assert run.verdict is Verdict.CAREFUL_LOOK
            # The speculative one is left out, as the PR page hides it by default.
            assert pr.severity_counts == {"medium": 1}
            token = session.scalar(
                select(Finding).where(Finding.title == "Hard-coded GitHub token")
            )
            assert token is not None
            assert token.anchor_status is AnchorStatus.UNANCHORED

    def test_a_decision_without_real_evidence_counts_as_plausible(self, tmp_path: Path) -> None:
        invented = {"status": "refuted", "evidence": _evidence("no such code here", 6)}
        h = Harness(tmp_path, Scenario(verifications={"SQL": invented}))
        sql = _findings(h, _analyse(h))[MERGED_SQL_TITLE]
        assert sql.state is FindingState.OPEN
        assert sql.verification["status"] == "plausible"
        assert sql.confidence_basis.startswith(
            "the verifier said refuted, but none of its quoted evidence was found in the code"
        )

    def test_a_refuted_protected_subject_is_kept_as_plausible(self, tmp_path: Path) -> None:
        refuted = {
            "status": "refuted",
            "severity": "low",
            "evidence": _evidence(SQL_QUOTE, 6),
            "notes": "The caller holds the lock already.",
            "protected_subject": "concurrency",
        }
        h = Harness(tmp_path, Scenario(verifications={"SQL": refuted}))
        run_id = _analyse(h)
        sql = _findings(h, run_id)[MERGED_SQL_TITLE]
        assert sql.state is FindingState.OPEN
        assert sql.confidence_tier is ConfidenceTier.LIKELY
        # An overruled refutation does not lower the severity either.
        assert sql.severity is Severity.HIGH
        assert sql.verification["status"] == "plausible"
        assert sql.verification["subject"] == "concurrency"
        assert sql.verification["verifier_said"] == "refuted"
        assert sql.verification["kept"] == (
            "Kept: refutations are not accepted for concurrency findings."
        )
        assert sql.verification["notes"] == "The caller holds the lock already."
        assert sql.confidence_basis.startswith(
            "the verifier said refuted, but refutations are not accepted for concurrency "
            "findings, so it is kept as plausible"
        )
        assert _verifier_run(h, run_id).agent_version == VERIFIER_VERSION == 2

    def test_a_named_subject_does_not_change_other_decisions(self, tmp_path: Path) -> None:
        confirmed = {
            "status": "confirmed",
            "evidence": _evidence(SQL_QUOTE, 6),
            "protected_subject": "memory_safety",
        }
        h = Harness(tmp_path, Scenario(verifications={"SQL": confirmed}))
        sql = _findings(h, _analyse(h))[MERGED_SQL_TITLE]
        assert sql.confidence_tier is ConfidenceTier.CONFIRMED
        assert sql.verification["subject"] == "memory_safety"
        assert "kept" not in sql.verification

    def test_a_protected_refutation_without_real_evidence_is_still_unconfirmed(
        self, tmp_path: Path
    ) -> None:
        invented = {
            "status": "refuted",
            "evidence": _evidence("no such code here", 6),
            "protected_subject": "behaviour_change",
        }
        h = Harness(tmp_path, Scenario(verifications={"SQL": invented}))
        sql = _findings(h, _analyse(h))[MERGED_SQL_TITLE]
        assert sql.state is FindingState.OPEN
        assert sql.verification["status"] == "plausible"
        assert "kept" not in sql.verification
        assert sql.confidence_basis.startswith(
            "the verifier said refuted, but none of its quoted evidence was found in the code"
        )

    def test_the_claude_code_path_sends_the_same_schema_in_order(self, tmp_path: Path) -> None:
        h = _without_spending_limit(Harness(tmp_path))
        runner = HarnessRunner(h)
        h.services.llm = _gateway(h, runner)
        _analyse(h)
        verify = [c for c in runner.calls if c.mcp is not None and c.schema is not None]
        assert verify
        assert all(c.schema == VERIFICATION_SCHEMA for c in verify)
        args = ClaudeCode(tmp_path).arguments(verify[0], tmp_path / "s.txt", None)
        sent = json.loads(args[args.index("--json-schema") + 1])
        assert list(sent["properties"]) == SCHEMA_ORDER

    def test_through_claude_code_the_other_checks_wait_for_the_first_to_start(
        self, tmp_path: Path
    ) -> None:
        h = _without_spending_limit(Harness(tmp_path))
        events: list[str] = []

        class Recording(HarnessRunner):
            def __call__(self, call: ClaudeCodeCall) -> ClaudeCodeResult:
                tool_check = call.mcp is not None and call.schema is not None
                if tool_check:
                    # Time for a sibling released too early to show up first.
                    time.sleep(0.3)
                    events.append("check")
                    if call.on_start is not None:
                        call.on_start()
                elif "`checks` field" in call.prompt:
                    events.append("together")
                return super().__call__(call)

        runner = Recording(h)
        h.services.llm = _gateway(h, runner)
        _analyse(h)
        # The tool-using check writes the pack's cache entry; the batch check starts after it.
        assert events[:2] == ["check", "together"]

    def test_an_advisor_is_offered_to_the_tool_using_check(self, tmp_path: Path) -> None:
        h = _without_spending_limit(Harness(tmp_path))
        runner = HarnessRunner(h)
        h.services.llm = _gateway(h, runner)
        with session_scope(h.sessions) as session:
            save_model_choices(session, {"advisor": "claude-opus-5-5"})
        _analyse(h)
        checks = [c for c in runner.calls if c.mcp is not None and c.schema is not None]
        assert checks
        assert {c.advisor for c in checks} == {"claude-opus-5-5"}
        assert all(c.prompt.endswith(ADVISOR_NOTE) for c in checks)
        # Only the tool-using check: every other call goes without.
        assert {c.advisor for c in runner.calls if c not in checks} == {None}

    def test_without_an_advisor_none_is_offered(self, tmp_path: Path) -> None:
        h = _without_spending_limit(Harness(tmp_path))
        runner = HarnessRunner(h)
        h.services.llm = _gateway(h, runner)
        _analyse(h)
        assert {c.advisor for c in runner.calls} == {None}
        assert not any(ADVISOR_NOTE in c.prompt for c in runner.calls)

    def test_checks_together_send_the_shared_pack_schema(self, tmp_path: Path) -> None:
        h = _without_spending_limit(Harness(tmp_path))
        runner = HarnessRunner(h)
        h.services.llm = _gateway(h, runner)
        key_error = _findings(h, _analyse(h))[KEY_ERROR]
        assert key_error.verification["method"] == "together"
        together = [c for c in runner.calls if "`checks` field" in c.prompt]
        reviews = [c for c in runner.calls if "`review` field" in c.prompt]
        assert together
        assert reviews
        # The same schema and system prompt as the reviewers: their cache entry is reused.
        assert all(c.schema == SHARED_PACK_SCHEMA for c in together)
        assert {c.system for c in together} == {reviews[0].system}

    def test_evidence_is_relocated_like_an_anchor(self, tmp_path: Path) -> None:
        moved = {"status": "confirmed", "evidence": _evidence(SORT_QUOTE, 1)}
        h = Harness(tmp_path, Scenario(verifications={"KeyError": moved}))
        key_error = _findings(h, _analyse(h))[KEY_ERROR]
        assert key_error.confidence_tier is ConfidenceTier.CONFIRMED
        assert key_error.verification["evidence"][0]["start_line"] == 5

    def test_severity_is_re_rated(self, tmp_path: Path) -> None:
        lower = {"status": "confirmed", "severity": "low", "evidence": _evidence(SORT_QUOTE, 5)}
        h = Harness(tmp_path, Scenario(verifications={"KeyError": lower}))
        key_error = _findings(h, _analyse(h))[KEY_ERROR]
        assert key_error.severity is Severity.LOW
        assert key_error.verification["original_severity"] == "medium"

    def test_failure_leaves_the_finding_unverified(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(verify_reply=Reply.error(400, "invalid_request_error")))
        run_id = _analyse(h)
        sql = _findings(h, run_id)[MERGED_SQL_TITLE]
        assert sql.confidence_tier is ConfidenceTier.LIKELY
        assert sql.verification["status"] == "failed"
        assert sql.confidence_basis.startswith("verification failed (")
        assert "raised independently by 2 checks" in sql.confidence_basis
        # The medium finding is checked together, without the failing tool-using check.
        assert _findings(h, run_id)[KEY_ERROR].verification["status"] == "plausible"
        agent = _verifier_run(h, run_id)
        assert (agent.status, agent.error) == (
            AgentRunStatus.PARTIAL,
            "1 finding(s) could not be verified",
        )

    def test_a_failed_check_together_is_tried_again_in_halves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        count_quote = 'return db.execute("SELECT count(*) FROM orders")'
        scan: dict[str, Any] = {
            "why_it_matters": "It matters.",
            "detail": "Details.",
            "assumptions": [],
            "suggested_fix": None,
            "category": "performance",
            "severity": "medium",
            "title": "count_orders scans the whole table",
            "path": "api.py",
            "side": "RIGHT",
            "start_line": 11,
            "end_line": 11,
            "quote": count_quote,
        }
        answer = {
            "findings": [*review_findings(), scan],
            "files_examined": ["api.py"],
            "categories_checked": ["correctness", "performance"],
        }
        h = Harness(tmp_path, Scenario(agent_replies={"correctness": Reply.json(answer)}))
        normal = h.batch_verifier_reply

        def only_one_at_a_time(body: dict[str, Any]) -> Reply:
            # An answer about several findings breaks; one about a single finding works.
            if body["messages"][0]["content"].count("Finding to check (JSON)") > 1:
                return Reply.error(500, "api_error")
            return normal(body)

        monkeypatch.setattr(h, "batch_verifier_reply", only_one_at_a_time)
        run_id = _analyse(h)
        findings = _findings(h, run_id)
        for title in (KEY_ERROR, "count_orders scans the whole table"):
            assert findings[title].verification["status"] == "plausible", title
        with h.sessions() as session:
            batches = session.scalars(
                select(LlmCall.error).where(LlmCall.purpose == "verify:batch")
            ).all()
        # The pair failed, then each half was checked on its own.
        assert len(batches) == 3
        assert sum(1 for error in batches if error) == 1
        steps = [line["text"] for line in _verifier_run(h, run_id).activity]
        assert "the check failed; trying again in halves" in steps

    def test_checks_together_that_fail_or_leave_a_finding_out(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(batch_verify_reply=Reply.error(500, "api_error")))
        key_error = _findings(h, _analyse(h))[KEY_ERROR]
        assert key_error.verification["status"] == "failed"
        assert key_error.verification["method"] == "together"
        assert key_error.confidence_basis.startswith("verification failed (verify:batch: ")
        empty = Harness(tmp_path / "empty", Scenario(batch_verify_reply=Reply.json({"checks": []})))
        left_out = _findings(empty, _analyse(empty))[KEY_ERROR]
        assert left_out.verification["error"] == "the finding was left out of the answer"

    def test_refusal_and_bad_output(self, tmp_path: Path) -> None:
        refusal = Reply(
            blocks=[], stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber"}
        )
        h = Harness(tmp_path, Scenario(verify_reply=refusal))
        sql = _findings(h, _analyse(h))[MERGED_SQL_TITLE]
        assert sql.verification["error"] == "the model declined (cyber)"
        assert parse_outcome("not json").error == "the decision did not match the schema"
        assert parse_outcome('{"status": "maybe"}').status == "failed"
        placeholder = '{"status": "plausible", "severity": "low", "evidence": [], "notes": "x"}'
        assert parse_outcome(placeholder).notes == ""
        # Answers in the shape before protected_subject existed still parse, as no subject.
        assert parse_outcome(placeholder).subject == "none"
        named = '{"status": "refuted", "severity": "high", "protected_subject": "concurrency"}'
        assert parse_outcome(named).subject == "concurrency"
        unknown = '{"status": "refuted", "severity": "high", "protected_subject": "style"}'
        assert parse_outcome(unknown).status == "failed"

    def test_cut_off_answer(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(verify_reply=Reply.json({}, stop_reason="max_tokens")))
        sql = _findings(h, _analyse(h))[MERGED_SQL_TITLE]
        assert sql.verification["error"] == "the answer was cut off"

    def test_the_cap_limits_the_checks_with_tools(self, h: Harness) -> None:
        h.services.settings = dataclasses.replace(h.services.settings, max_verifications=0)
        run_id = _analyse(h)
        findings = _findings(h, run_id)
        sql = findings[MERGED_SQL_TITLE]
        assert sql.verification == {"status": "not_run", "reason": "over the verification cap"}
        assert sql.confidence_basis.endswith("not verified: over the verification cap")
        # Medium findings are checked together, outside the cap.
        assert findings[KEY_ERROR].verification["status"] == "plausible"
        agent = _verifier_run(h, run_id)
        assert agent.status is AgentRunStatus.PARTIAL
        assert agent.selection_reason.endswith("1 plausible; 1 over the cap")

    def test_resumed_stage_does_not_verify_twice(self, h: Harness) -> None:
        run_id = _analyse(h)
        before = len(h.anthropic.requests)
        stage_verify(h.services, run_id)
        assert len(h.anthropic.requests) == before
        assert _verifier_run(h, run_id).status is AgentRunStatus.DONE

    def test_nothing_to_verify_records_no_check(self, tmp_path: Path) -> None:
        quiet = Reply.json({"findings": [], "files_examined": [], "categories_checked": []})
        h = Harness(tmp_path, Scenario(with_secret=False, review_reply=quiet))
        run_id = _analyse(h)
        with h.sessions() as session:
            agents = session.scalars(select(AgentRun.agent_slug).where(AgentRun.run_id == run_id))
            assert "verifier" not in set(agents)


def _finding(fid: int, severity: Severity, **kwargs: Any) -> Finding:
    values: dict[str, Any] = {
        "id": fid,
        "severity": severity,
        "state": FindingState.OPEN,
        "anchor_status": AnchorStatus.EXACT,
        "verification": {"status": "not_run"},
    }
    values.update(kwargs)
    return Finding(**values)


class TestChoose:
    def test_order_and_cap(self) -> None:
        findings = [
            _finding(1, Severity.MEDIUM),
            _finding(2, Severity.CRITICAL),
            _finding(3, Severity.HIGH),
            _finding(4, Severity.LOW),
            _finding(5, Severity.HIGH, anchor_status=AnchorStatus.UNANCHORED),
            _finding(6, Severity.HIGH, state=FindingState.DISMISSED),
            _finding(7, Severity.HIGH, verification={"status": "deterministic"}),
            _finding(8, Severity.HIGH, verification={"status": "confirmed"}),
        ]
        assert [f.id for f in findings if needs_verification(f)] == [1, 2, 3]
        choice = choose(findings, 3)
        # One decision already exists, so two more fit under the cap; the medium finding is
        # checked together.
        assert [f.id for f in choice.with_tools] == [2, 3]
        assert [f.id for f in choice.together] == [1]
        assert choice.over_cap == []
        tight = choose(findings, 2)
        assert ([f.id for f in tight.with_tools], [f.id for f in tight.over_cap]) == ([2], [3])

    def test_medium_findings_checked_together_up_to_a_limit(self) -> None:
        findings = [_finding(n, Severity.MEDIUM) for n in range(1, BATCH_MAX + 3)]
        choice = choose(findings, 10)
        assert choice.with_tools == []
        assert [f.id for f in choice.together] == list(range(1, BATCH_MAX + 1))
        assert [f.id for f in choice.over_cap] == [BATCH_MAX + 1, BATCH_MAX + 2]
