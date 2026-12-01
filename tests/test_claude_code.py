from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.agent_registry import load_agents
from assay.analysis.context_pack import ContextPack
from assay.app_settings import model_source, save_model_source, save_spending
from assay.chat.conversation import answer, ask, transcript_prompt
from assay.chat.tools import TOOL_DEFINITIONS, ToolOutcome
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    AppSetting,
    ChatMessage,
    Conversation,
    Finding,
    LlmCall,
    RunStatus,
)
from assay.github.urls import parse_pr_ref
from assay.llm.claude_code import (
    ClaudeCode,
    ClaudeCodeCall,
    ClaudeCodeError,
    ClaudeCodeResult,
    UsageLimitError,
    parse_output,
)
from assay.llm.claude_code import Runner as ClaudeCodeRunner
from assay.llm.gateway import (
    CLAUDE_CODE_SOURCE,
    LimitReachedError,
    LlmError,
    LlmGateway,
    LlmRequest,
    SharedSchema,
    SystemBlock,
    ToolTask,
    claude_code_prompt,
)
from assay.llm.tool_server import ToolServer, mcp_tools
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.specialists import agent_request
from assay.review.schema import SHARED_PACK_SCHEMA
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import LEAKED_TOKEN, SQL_QUOTE, Harness, Scenario
from tests.llm_fake import Reply

FAKE = Path(__file__).with_name("fake_claude.py")
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"


def _result(**overrides: Any) -> dict[str, Any]:
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "text",
        "structured_output": {"ok": True},
        "stop_reason": "end_turn",
        "session_id": "s",
        "total_cost_usd": 0.5,
        "usage": {"input_tokens": 1, "output_tokens": 2},
        **overrides,
    }


def _stream(*events: dict[str, Any]) -> str:
    return "\n".join(json.dumps(e) for e in events)


# --- the runner -----------------------------------------------------------------------------


class TestParseOutput:
    def test_success(self) -> None:
        result = parse_output(
            "noise\n" + _stream({"type": "system"}, _result()), 0, "", "claude-sonnet-5-5"
        )
        assert result.structured == {"ok": True}
        assert (result.input_tokens, result.output_tokens, result.cost_usd) == (1, 2, 0.5)
        assert result.model == "claude-sonnet-5-5"
        assert len(result.events) == 2

    def test_the_advisor_s_tokens_count_with_the_call(self) -> None:
        usage = {
            "input_tokens": 4,
            "output_tokens": 138,
            "iterations": [
                {"type": "message", "input_tokens": 2, "output_tokens": 26},
                {"type": "advisor_message", "input_tokens": 4290, "output_tokens": 548},
                {"type": "message", "input_tokens": 2, "output_tokens": 112},
            ],
        }
        result = parse_output(_stream(_result(usage=usage)), 0, "", "claude-sonnet-5-5")
        assert (result.input_tokens, result.output_tokens) == (4294, 686)
        assert result.model == "claude-sonnet-5-5"

    def test_the_model_that_did_the_work(self) -> None:
        usage = {
            "claude-haiku-4-5": {"outputTokens": 5},
            "claude-sonnet-5-5": {"outputTokens": 900},
        }
        result = parse_output(_stream(_result(modelUsage=usage)), 0, "", "sonnet")
        assert result.model == "claude-sonnet-5-5"

    def test_no_result_is_an_error(self) -> None:
        with pytest.raises(ClaudeCodeError, match="no result: not logged in"):
            parse_output("{not json\n", 1, "not logged in\n", "m")

    def test_an_error_result(self) -> None:
        with pytest.raises(ClaudeCodeError, match=r"failed \(HTTP 429\): limit"):
            parse_output(
                _stream(_result(is_error=True, api_error_status=429, result="limit")), 0, "", "m"
            )
        with pytest.raises(ClaudeCodeError, match="error_max_turns"):
            parse_output(_stream(_result(subtype="error_max_turns", result="")), 0, "", "m")

    def test_structured_output_that_is_not_an_object(self) -> None:
        assert parse_output(_stream(_result(structured_output=[1])), 0, "", "m").structured is None


class TestArguments:
    def test_isolated_plain_call(self, tmp_path: Path) -> None:
        runner = ClaudeCode(tmp_path)
        args = runner.arguments(
            ClaudeCodeCall(model="claude-haiku-5-5", system="s", prompt="p"),
            tmp_path / "s.txt",
            None,
        )
        assert args[:2] == ["claude", "-p"]
        for flag in ("--strict-mcp-config", "--no-session-persistence", "--verbose"):
            assert flag in args
        assert args[args.index("--tools") + 1] == ""
        assert args[args.index("--setting-sources") + 1] == "project"
        assert args[args.index("--output-format") + 1] == "stream-json"
        assert "--json-schema" not in args
        assert "--mcp-config" not in args
        assert "--effort" not in args

    def test_schema_tools_and_effort(self, tmp_path: Path) -> None:
        args = ClaudeCode(tmp_path).arguments(
            ClaudeCodeCall(
                model="m",
                system="s",
                prompt="p",
                schema=SCHEMA,
                effort="high",
                mcp={"name": "repo", "url": "http://x"},
                allowed_tools=("mcp__repo__a", "mcp__repo__b"),
            ),
            tmp_path / "s.txt",
            tmp_path / "m.json",
        )
        assert json.loads(args[args.index("--json-schema") + 1]) == SCHEMA
        assert args[args.index("--effort") + 1] == "high"
        assert args[args.index("--mcp-config") + 1] == str(tmp_path / "m.json")
        assert args[args.index("--allowedTools") + 1] == "mcp__repo__a,mcp__repo__b"
        assert "--advisor" not in args

    def test_an_advisor(self, tmp_path: Path) -> None:
        call = ClaudeCodeCall(model="m", system="s", prompt="p", advisor="claude-opus-5-5")
        args = ClaudeCode(tmp_path).arguments(call, tmp_path / "s.txt", None)
        assert args[args.index("--advisor") + 1] == "claude-opus-5-5"

    def test_an_api_key_in_the_environment_is_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "y")
        env = ClaudeCode(tmp_path).environment()
        assert "ANTHROPIC_API_KEY" not in env
        assert "ANTHROPIC_AUTH_TOKEN" not in env
        assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
        assert "CLAUDE_CODE_PROMPT_CACHE_TTL" not in env

    def test_the_cache_lifetime_is_set_per_call(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_STRUCTURED", json.dumps({"ok": True}))
        call = ClaudeCodeCall(model="m", system="s", prompt="p", schema=SCHEMA, cache_ttl="5m")
        _fake(tmp_path)(call)
        assert _recorded(tmp_path)["env"]["CLAUDE_CODE_PROMPT_CACHE_TTL"] == "5m"
        _fake(tmp_path)(ClaudeCodeCall(model="m", system="s", prompt="p", schema=SCHEMA))
        assert _recorded(tmp_path)["env"]["CLAUDE_CODE_PROMPT_CACHE_TTL"] is None


def _fake(tmp_path: Path, timeout: float = 60.0) -> ClaudeCode:
    return ClaudeCode(tmp_path / "work", (sys.executable, str(FAKE)), timeout=timeout)


def _recorded(tmp_path: Path) -> dict[str, Any]:
    return dict(json.loads((tmp_path / "work" / "fake_claude_call.json").read_text("utf-8")))


class TestRunning:
    def test_a_structured_call(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_STRUCTURED", json.dumps({"ok": True}))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-reach")
        result = _fake(tmp_path)(
            ClaudeCodeCall(
                model="claude-haiku-5-5", system="the system", prompt="hi", schema=SCHEMA
            )
        )
        assert result.structured == {"ok": True}
        assert (result.cost_usd, result.cache_read, result.cache_write) == (0.0123, 30, 40)
        assert result.model == "claude-haiku-5-5"
        call = _recorded(tmp_path)
        assert (call["system"], call["prompt"]) == ("the system", "hi")
        assert call["env"]["ANTHROPIC_API_KEY"] is None
        assert call["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
        assert Path(call["cwd"]).resolve() == (tmp_path / "work").resolve()
        # The prompt file is removed after the run.
        assert list((tmp_path / "work").glob("*.system.txt")) == []

    @pytest.mark.parametrize(
        ("mode", "message"),
        [
            ("error", "HTTP 429"),
            ("silent", "returned no result"),
            ("exit", "not logged in"),
        ],
    )
    def test_failures(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, message: str
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
        with pytest.raises(ClaudeCodeError, match=message):
            _fake(tmp_path)(ClaudeCodeCall(model="m", system="s", prompt="p"))

    def test_a_usage_limit_is_its_own_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "error")
        with pytest.raises(UsageLimitError, match="usage limit reached"):
            _fake(tmp_path)(ClaudeCodeCall(model="m", system="s", prompt="p"))

    def test_a_usage_limit_with_its_reset_time(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        message = "You've hit your 5-hour limit · resets 3:20pm (Asia/Kolkata)"
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "limit")
        monkeypatch.setenv("FAKE_CLAUDE_LIMIT", message)
        with pytest.raises(UsageLimitError, match=r"HTTP 429.*5-hour limit") as plain:
            _fake(tmp_path)(ClaudeCodeCall(model="m", system="s", prompt="p"))
        assert plain.value.resets_at is None
        # Newer Claude Code also says when in a rate-limit event.
        monkeypatch.setenv("FAKE_CLAUDE_RESETS_AT", "1796120400")
        with pytest.raises(UsageLimitError) as hinted:
            _fake(tmp_path)(ClaudeCodeCall(model="m", system="s", prompt="p"))
        assert hinted.value.resets_at == 1796120400

    def test_the_reset_time_may_sit_on_the_event_itself(self) -> None:
        lines = [
            json.dumps({"type": "rate_limit_event", "resetsAt": 5}),
            json.dumps({"type": "rate_limit_event", "rate_limit_info": "odd"}),
            json.dumps(_result(is_error=True, api_error_status=429, result="limit")),
        ]
        with pytest.raises(UsageLimitError) as hit:
            parse_output("\n".join(lines), 0, "", "m")
        assert hit.value.resets_at == 5

    def test_the_start_of_the_answer_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_STRUCTURED", json.dumps({"ok": True}))
        started: list[int] = []
        result = _fake(tmp_path)(
            ClaudeCodeCall(
                model="m",
                system="s",
                prompt="p",
                schema=SCHEMA,
                on_start=lambda: started.append(1),
            )
        )
        assert started == [1]
        assert "--include-partial-messages" in _recorded(tmp_path)["args"]
        # The streamed pieces are not kept: only the finished events are.
        assert all(e.get("type") != "stream_event" for e in result.events)
        assert result.structured == {"ok": True}

    def test_a_large_prompt(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_STRUCTURED", json.dumps({"ok": True}))
        prompt = "x" * 3_000_000
        _fake(tmp_path)(ClaudeCodeCall(model="m", system="s", prompt=prompt, schema=SCHEMA))
        assert _recorded(tmp_path)["prompt"] == prompt

    def test_timeout(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
        with pytest.raises(ClaudeCodeError, match="did not finish within 1s"):
            _fake(tmp_path, timeout=1.0)(ClaudeCodeCall(model="m", system="s", prompt="p"))

    def test_not_installed(self, tmp_path: Path) -> None:
        runner = ClaudeCode(tmp_path, ("assay-no-such-claude-binary",))
        with pytest.raises(ClaudeCodeError, match="not installed or not on PATH"):
            runner(ClaudeCodeCall(model="m", system="s", prompt="p"))


# --- the tool server ------------------------------------------------------------------------


def _tool(name: str, tool_input: dict[str, Any]) -> ToolOutcome:
    return ToolOutcome(
        f"{name} read {tool_input.get('path')}", False, f"read {tool_input.get('path')}"
    )


class TestToolServer:
    def test_messages(self) -> None:
        with ToolServer(TOOL_DEFINITIONS, _tool) as server:
            self._exchange(server)

    def _exchange(self, server: ToolServer) -> None:
        init = server.handle({"id": 1, "method": "initialize", "params": {"protocolVersion": "x"}})
        assert init is not None
        assert init["result"]["protocolVersion"] == "x"
        assert server.handle({"method": "notifications/initialized"}) is None
        listed = server.handle({"id": 2, "method": "tools/list"})
        assert listed is not None
        assert [t["name"] for t in listed["result"]["tools"]] == [
            d["name"] for d in TOOL_DEFINITIONS
        ]
        called = server.handle(
            {
                "id": 3,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": "api.py"}},
            }
        )
        assert called is not None
        assert called["result"] == {
            "content": [{"type": "text", "text": "read_file read api.py"}],
            "isError": False,
        }
        unknown = server.handle({"id": 4, "method": "tools/call", "params": {"name": "rm"}})
        assert unknown is not None
        assert unknown["result"]["isError"] is True
        missing = server.handle({"id": 5, "method": "resources/list"})
        assert missing is not None
        assert missing["error"]["code"] == -32601
        assert server.handle({"id": 6, "method": "ping"}) == {
            "jsonrpc": "2.0",
            "id": 6,
            "result": {},
        }
        assert [c.summary for c in server.calls] == ["read api.py", "unknown tool rm"]
        assert server.allowed == (
            "mcp__repo__list_files",
            "mcp__repo__read_file",
            "mcp__repo__search_code",
        )

    def test_http(self) -> None:
        with ToolServer(TOOL_DEFINITIONS, _tool) as server:
            base = server.url.rsplit("/", 1)[0]

            def post(url: str, data: bytes) -> int:
                request = urllib.request.Request(url, data=data, method="POST")  # noqa: S310
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
                        return int(response.status)
                except urllib.error.HTTPError as exc:
                    exc.close()
                    return exc.code

            ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
            assert post(server.url, ping) == 200
            assert post(base + "/wrong", ping) == 404
            assert post(server.url, b"{not json") == 400
            assert post(server.url, b"[1]") == 400
            notice = json.dumps({"jsonrpc": "2.0", "method": "notifications/x"}).encode()
            assert post(server.url, notice) == 202
            with pytest.raises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(server.url, timeout=5)  # noqa: S310
            raised.value.close()
            assert raised.value.code == 405

    def test_listing_shape(self) -> None:
        listed = mcp_tools(TOOL_DEFINITIONS)
        assert set(listed[0]) == {"name", "description", "inputSchema"}

    def test_through_the_fake_claude(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(
            "FAKE_CLAUDE_TOOL", json.dumps({"name": "read_file", "arguments": {"path": "api.py"}})
        )
        with ToolServer(TOOL_DEFINITIONS, _tool) as server:
            result = _fake(tmp_path)(
                ClaudeCodeCall(
                    model="m",
                    system="s",
                    prompt="p",
                    mcp={"name": "repo", "url": server.url},
                    allowed_tools=server.allowed,
                )
            )
        assert result.text == "read_file read api.py"
        assert _recorded(tmp_path)["tools"] == ["read_file", "search_code", "list_files"]
        assert [c.name for c in server.calls] == ["read_file"]


# --- the gateway ----------------------------------------------------------------------------


class FakeRunner:
    def __init__(self, result: ClaudeCodeResult | Exception) -> None:
        self.result = result
        self.calls: list[ClaudeCodeCall] = []

    def __call__(self, call: ClaudeCodeCall) -> ClaudeCodeResult:
        self.calls.append(call)
        if isinstance(self.result, Exception):
            raise self.result
        if call.on_start is not None:
            call.on_start()
        return self.result


def _cc_result(**overrides: Any) -> ClaudeCodeResult:
    values: dict[str, Any] = {
        "structured": {"ok": True},
        "text": "",
        "model": "claude-haiku-5-5",
        "input_tokens": 1,
        "output_tokens": 2,
        "cache_read": 3,
        "cache_write": 4,
        "cost_usd": 0.25,
        "stop_reason": "end_turn",
        "session_id": "s",
        **overrides,
    }
    return ClaudeCodeResult(**values)


def _gateway(h: Harness, runner: ClaudeCodeRunner) -> LlmGateway:
    return LlmGateway(
        h.anthropic.client(),
        h.sessions,
        source=lambda: CLAUDE_CODE_SOURCE,
        claude_code=runner,
    )


def _request(**overrides: Any) -> LlmRequest:
    values: dict[str, Any] = {
        "purpose": "triage",
        "model": "claude-haiku-5-5",
        "system": [SystemBlock("one"), SystemBlock(f"token {LEAKED_TOKEN}")],
        "user": f"user {LEAKED_TOKEN}",
        "schema": SCHEMA,
        **overrides,
    }
    return LlmRequest(**values)


class TestGateway:
    def test_api_is_the_default(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        assert not h.services.llm.uses_claude_code()

    def test_the_cached_pack_is_the_whole_system_prompt(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        runner = FakeRunner(_cc_result())
        blocks = [SystemBlock("pack", cache=True), SystemBlock("plan"), SystemBlock("agent")]
        _gateway(h, runner).complete_json(_request(system=blocks, user="task"))
        sent = runner.calls[0]
        # Agents that share the pack send the same system prompt, so they share its cache.
        assert sent.system == "pack"
        assert sent.prompt == "plan\n\nagent\n\ntask"

    def test_without_a_cached_block_everything_stays_in_the_system_prompt(self) -> None:
        system, prompt = claude_code_prompt([SystemBlock("a"), SystemBlock("b")], "q")
        assert (system, prompt) == ("a\n\nb", "q")
        system, prompt = claude_code_prompt([SystemBlock("a", cache=True)], "q")
        assert (system, prompt) == ("a", "q")

    def test_a_shared_schema_is_sent_and_its_field_taken(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        shared = SharedSchema("review", SHARED_PACK_SCHEMA)
        runner = FakeRunner(_cc_result(structured={"review": {"ok": True}}))
        result = _gateway(h, runner).complete_json(_request(shared_schema=shared))
        assert result.data == {"ok": True}
        sent = runner.calls[0]
        # Every call on the pack sends the same schema, so their cache prefix is the same.
        assert sent.schema == SHARED_PACK_SCHEMA
        assert sent.prompt.endswith(
            "Give your answer as the `review` field of the structured output, and leave the "
            "other fields out."
        )

    def test_a_shared_schema_answer_in_the_wrong_field(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        shared = SharedSchema("review", SHARED_PACK_SCHEMA)
        runner = FakeRunner(_cc_result(structured={"plan": {"ok": True}}, text=""))
        with pytest.raises(LlmError, match="no structured answer"):
            _gateway(h, runner).complete_json(_request(shared_schema=shared))

    def test_a_shared_schema_answer_repaired_from_text(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        shared = SharedSchema("review", SHARED_PACK_SCHEMA)
        # Cut off in the middle of the second finding: the first is kept, out of its field.
        text = '{"review": {"findings": [{"title": "a"}, {"title": "b'
        runner = FakeRunner(_cc_result(structured=None, text=text))
        result = _gateway(h, runner).complete_json(_request(shared_schema=shared, repair=True))
        assert result.data == {"findings": [{"title": "a"}]}

    def test_after_a_usage_limit_calls_wait_for_the_reset(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        now = [datetime(2026, 12, 1, 8, 0, tzinfo=UTC)]
        runner = FakeRunner(
            UsageLimitError("Claude Code failed (HTTP 429): limit hit · resets 9:30am (UTC)")
        )
        gateway = LlmGateway(
            h.anthropic.client(),
            h.sessions,
            source=lambda: CLAUDE_CODE_SOURCE,
            claude_code=runner,
            now=lambda: now[0],
        )
        reset = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            runs = [AnalysisRun(pr_id=pr.id, status=RunStatus.DONE) for _ in range(2)]
            session.add_all(runs)
            session.flush()
            first, second = (r.id for r in runs)
        with pytest.raises(LimitReachedError, match=r"usage limit reached; .*limit hit") as hit:
            gateway.complete_json(_request(run_id=first))
        assert hit.value.resets_at == reset
        assert gateway.usage_limit_until() == reset
        # Held back: refused at once, without starting Claude Code or logging a call.
        with pytest.raises(LimitReachedError, match="not tried before it resets"):
            gateway.complete_json(_request(run_id=second))
        assert len(runner.calls) == 1
        with h.sessions() as session:
            assert len(session.scalars(select(LlmCall)).all()) == 1
        # Each run hears once that the limit stopped it.
        assert gateway.usage_limit_met(first) == reset
        assert gateway.usage_limit_met(first) is None
        assert gateway.usage_limit_met(second) == reset
        # Once it resets, the next call tries again.
        now[0] = reset
        assert gateway.usage_limit_until() is None
        runner.result = _cc_result()
        assert gateway.complete_json(_request()).data == {"ok": True}
        assert len(runner.calls) == 2

    def test_the_hold_is_only_for_claude_code(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        source = [CLAUDE_CODE_SOURCE]
        runner = FakeRunner(UsageLimitError("Claude Code failed (HTTP 429): limit hit"))
        gateway = LlmGateway(
            h.anthropic.client(), h.sessions, source=lambda: source[0], claude_code=runner
        )
        with pytest.raises(LimitReachedError):
            gateway.complete_json(_request())
        until = gateway.usage_limit_until()
        assert until is not None
        # Half an hour when the message says nothing of the reset.
        assert timedelta(minutes=29) < until - datetime.now(UTC) <= timedelta(minutes=30)
        source[0] = "api"
        assert gateway.usage_limit_until() is None

    def test_a_structured_call_is_logged_as_claude_code(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        runner = FakeRunner(_cc_result())
        started: list[int] = []
        result = _gateway(h, runner).complete_json(
            _request(on_stream_start=lambda: started.append(1))
        )
        assert result.data == {"ok": True}
        assert started == [1]
        sent = runner.calls[0]
        assert LEAKED_TOKEN not in sent.system
        assert LEAKED_TOKEN not in sent.prompt
        assert sent.system.startswith("one\n\ntoken ")
        assert h.anthropic.requests == []
        with h.sessions() as session:
            call = session.scalars(select(LlmCall)).one()
            assert (call.source, call.cost_usd, call.cache_read_tokens) == ("claude_code", 0.25, 3)
            assert call.id == result.call_id

    def test_refusal_missing_answer_and_failure(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        refused = _gateway(h, FakeRunner(_cc_result(stop_reason="refusal"))).complete_json(
            _request()
        )
        assert refused.refused
        with pytest.raises(LlmError, match="no structured answer"):
            _gateway(h, FakeRunner(_cc_result(structured=None))).complete_json(_request())
        with pytest.raises(LlmError, match="triage: usage limit"):
            _gateway(h, FakeRunner(ClaudeCodeError("usage limit"))).complete_json(_request())
        with h.sessions() as session:
            errors = [c.error for c in session.scalars(select(LlmCall)) if c.error]
        assert errors == ["usage limit"]

    def test_not_set_up(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        gateway = LlmGateway(h.anthropic.client(), h.sessions, source=lambda: CLAUDE_CODE_SOURCE)
        with pytest.raises(LlmError, match="not set up"):
            gateway.complete_json(_request())

    def test_a_tool_task_without_an_answer(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        task = ToolTask(
            purpose="verify",
            model="m",
            system=[SystemBlock("s")],
            prompt="p",
            tools=TOOL_DEFINITIONS,
            max_turns=4,
            schema=SCHEMA,
        )
        runner = FakeRunner(_cc_result(structured=None))
        with pytest.raises(LlmError, match="verify: Claude Code gave no structured answer"):
            _gateway(h, runner).run_tool_task(task, _tool)
        assert runner.calls[0].max_turns == 6
        assert runner.calls[0].mcp is not None

    def test_calls_keep_the_cache_five_minutes_unless_asked_for_longer(
        self, tmp_path: Path
    ) -> None:
        h = Harness(tmp_path)
        runner = FakeRunner(_cc_result())
        gateway = _gateway(h, runner)
        gateway.complete_json(_request())
        gateway.complete_json(_request(long_cache=True))
        task = ToolTask(
            purpose="chat",
            model="m",
            system=[SystemBlock("s")],
            prompt="p",
            tools=TOOL_DEFINITIONS,
            max_turns=4,
        )
        gateway.run_tool_task(task, _tool)
        gateway.run_tool_task(replace(task, long_cache=True), _tool)
        assert [c.cache_ttl for c in runner.calls] == ["5m", None, "5m", None]

    def test_a_tool_task_reports_the_start_of_its_answer(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        started: list[int] = []
        task = ToolTask(
            purpose="verify",
            model="m",
            system=[SystemBlock("s")],
            prompt="p",
            tools=TOOL_DEFINITIONS,
            max_turns=4,
            schema=SCHEMA,
            on_stream_start=lambda: started.append(1),
        )
        runner = FakeRunner(_cc_result())
        _gateway(h, runner).run_tool_task(task, _tool)
        assert runner.calls[0].on_start is not None
        assert started == [1]


# --- the whole pipeline through Claude Code -------------------------------------------------


class HarnessRunner:
    """Answers Claude Code runs with the harness's scripted replies.

    A run with tools first reads the anchored file through the app's MCP server, as Claude
    Code would, then answers like the harness verifier (with a schema) or chat (without).
    """

    def __init__(self, h: Harness) -> None:
        self.h = h
        self.calls: list[ClaudeCodeCall] = []

    def _reviewer_with_tools(self, call: ClaudeCodeCall) -> ClaudeCodeResult:
        """A reviewer that may read code: it reads api.py over MCP, then answers as it would
        without tools."""
        assert call.mcp is not None
        _read_api(self, call.mcp["url"])
        body = {
            "system": [{"text": call.system}, {"text": call.prompt}],
            "messages": [{"role": "user", "content": call.prompt}],
            "output_config": {"format": {"type": "json_schema", "schema": call.schema}},
        }
        reply: Reply = self.h.respond(body)
        text = "".join(t for kind, t in reply.blocks if kind == "text")
        return _cc_result(structured=json.loads(text), model=call.model)

    def post(self, url: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._post(url, message)

    def _post(self, url: str, message: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - the app's own local server
            url, data=json.dumps(message).encode(), method="POST"
        )
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return dict(json.loads(response.read()))

    def __call__(self, call: ClaudeCodeCall) -> ClaudeCodeResult:
        self.calls.append(call)
        if call.mcp is not None and "rounds of tool calls" in call.prompt:
            return self._reviewer_with_tools(call)
        if call.mcp is not None:
            # The claim, without the advisor note a verifier with an advisor is given.
            text = call.prompt.split("\n\nYou have an advisor", 1)[0]
            claim = json.loads(text[text.index("{") :]) if call.schema is not None else None
            path = claim["location"]["path"] if claim else "api.py"
            read = self._post(
                call.mcp["url"],
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "read_file",
                        "arguments": {
                            "path": path,
                            "start_line": 1,
                            "end_line": 20,
                            "version": "head",
                            "repo": "",
                        },
                    },
                },
            )
            content = read["result"]["content"][0]["text"]
            if claim is None:
                return _cc_result(
                    structured=None, text=f"Read {len(content)} chars; see `api.py:6`."
                )
            return _cc_result(structured=self.h.verify_decision(claim), model=call.model)
        # The agent's own instructions lead the prompt (gateway.claude_code_prompt); the
        # harness finds an agent's role in the system blocks after the first.
        # A call on the shared pack sends the shared schema and names its field in the prompt
        # (gateway.SharedSchema): the harness answers for that field, and the answer goes in it.
        key = _shared_key(call)
        schema = SHARED_PACK_SCHEMA["properties"][key] if key else call.schema
        body = {
            "system": [{"text": call.system}, {"text": call.prompt}],
            "messages": [{"role": "user", "content": call.prompt}],
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        reply: Reply = self.h.respond(body)
        if reply.stop_reason == "refusal":
            return _cc_result(structured=None, stop_reason="refusal")
        text = "".join(t for kind, t in reply.blocks if kind == "text")
        answer = json.loads(text)
        return _cc_result(structured={key: answer} if key else answer, model=call.model)


def _read_api(runner: HarnessRunner, url: str) -> str:
    read = runner.post(
        url,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "read_file", "arguments": {"path": "api.py", "version": "head"}},
        },
    )
    return str(read["result"]["content"][0]["text"])


def _shared_key(call: ClaudeCodeCall) -> str | None:
    if call.schema != SHARED_PACK_SCHEMA:
        return None
    marker = "Give your answer as the `"
    start = call.prompt.index(marker) + len(marker)
    return call.prompt[start : call.prompt.index("`", start)]


class TestPipeline:
    def test_reviewers_share_one_schema_but_the_contract_agent_keeps_its_own(
        self, tmp_path: Path
    ) -> None:
        h = Harness(tmp_path)
        with h.sessions() as session:
            agents = {a.slug: a for a in load_agents(session)}
        pack = ContextPack(text="the pack", files_included=[])
        security = agent_request(h.services, agents["security"], pack, None, run_id=None)
        contract = agent_request(h.services, agents["contract"], pack, None, run_id=None)
        assert security.shared_schema == SharedSchema("review", SHARED_PACK_SCHEMA)
        assert contract.shared_schema is None
        assert "contract" not in SHARED_PACK_SCHEMA["properties"]

    def test_reviewers_read_code_through_claude_code(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(reviewer_tools="all"))
        runner = HarnessRunner(h)
        h.services.llm = _gateway(h, runner)
        with session_scope(h.sessions) as session:
            save_spending(session, 100.0, 100.0)
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
        run_analysis(h.services, run_id)
        reviewers = [c for c in runner.calls if c.mcp and "rounds of tool calls" in c.prompt]
        assert reviewers
        assert all(
            c.max_turns == h.services.settings.reviewer_tool_turns * 2 + 2 for c in reviewers
        )
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.status is RunStatus.DONE
            security = session.scalars(
                select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "security")
            ).one()
            assert security.status is AgentRunStatus.DONE, security.error
            assert any("api.py" in line["text"] for line in security.activity)

    def test_an_analysis_and_a_chat_through_claude_code(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        runner = HarnessRunner(h)
        h.services.llm = _gateway(h, runner)
        with session_scope(h.sessions) as session:
            # Each fake run costs $0.25: room for every call of the analysis.
            save_spending(session, 100.0, 100.0)
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
            pr_id = pr.id
        run_analysis(h.services, run_id)

        assert h.anthropic.requests == []
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.status is RunStatus.DONE
            sources = set(session.scalars(select(LlmCall.source)))
            assert sources == {"claude_code"}
            verified = [
                f.verification["status"]
                for f in session.scalars(select(Finding).where(Finding.run_id == run_id))
                if f.evidence and f.evidence[0].get("quote") == SQL_QUOTE
            ]
        assert "confirmed" in verified
        tool_runs = [c for c in runner.calls if c.mcp is not None]
        assert tool_runs
        assert all(c.allowed_tools for c in tool_runs)
        # An analysis's calls follow each other within seconds: five minutes of cache is enough.
        assert {c.cache_ttl for c in runner.calls} == {"5m"}
        analysis_calls = len(runner.calls)

        with session_scope(h.sessions) as session:
            conversation = ask(session, h.services, pr_id, "Where does sort go?")
            conversation_id = conversation.id
        answer(h.services, conversation_id)
        with h.sessions() as session:
            messages = list(
                session.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.conversation_id == conversation_id)
                    .order_by(ChatMessage.id)
                )
            )
        assert [m.role for m in messages] == ["user", "assistant", "user", "assistant"]
        assert messages[1].content[0]["name"] == "read_file"
        assert messages[2].context == {"activity": ["read api.py:1-11"]}
        assert messages[3].content[0]["text"].endswith("see `api.py:6`.")
        # A chat's next question may come minutes later: it keeps Claude Code's longer cache.
        assert [c.cache_ttl for c in runner.calls[analysis_calls:]] == [None]

    def test_a_failed_chat_says_why(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
            pr_id = pr.id
        run_analysis(h.services, run_id)
        errors: list[str | None] = []
        for runner in (
            FakeRunner(ClaudeCodeError("not logged in")),
            FakeRunner(_cc_result(structured=None, text=" ")),
        ):
            h.services.llm = _gateway(h, runner)
            with session_scope(h.sessions) as session:
                conversation_id = ask(session, h.services, pr_id, "Why?", new_conversation=True).id
            answer(h.services, conversation_id)
            with h.sessions() as session:
                row = session.get(Conversation, conversation_id)
                assert row is not None
                errors.append(row.error)
        assert errors == ["chat: not logged in", "Claude Code gave no answer. Ask again."]


class TestTranscript:
    def test_earlier_turns_as_text(self) -> None:
        history: list[dict[str, Any]] = [
            {"role": "user", "content": [{"type": "text", "text": "First?"}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "x"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Because."}]},
            {"role": "user", "content": "Second?"},
        ]
        assert transcript_prompt(history) == (
            "Earlier in this conversation:\n\nReviewer:\nFirst?\n\nYou answered:\nBecause.\n\n"
            "The reviewer's question now:\nSecond?"
        )
        assert transcript_prompt(history[:1]) == "First?"
        assert transcript_prompt([]) == ""


# --- settings over HTTP ---------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path) -> tuple[TestClient, Harness]:
    h = Harness(tmp_path)
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=None)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN}), h


class TestSettings:
    def test_choose_and_test(self, client: tuple[TestClient, Harness]) -> None:
        http, h = client
        status = http.get("/api/settings/model-source").json()
        assert status["source"] == "api"
        assert status["api_key_set"] is False
        assert isinstance(status["claude_code_found"], bool)
        saved = http.put("/api/settings/model-source", json={"source": "claude_code"}).json()
        assert saved["source"] == "claude_code"
        with h.sessions() as session:
            assert model_source(session) == "claude_code"
        assert http.put("/api/settings/model-source", json={"source": "other"}).status_code == 422

        # No advisor is chosen, so there is no advisor model to test.
        assert http.get("/api/settings/models").json()["roles"]["advisor"] == {
            "model": "",
            "default": "",
            "chosen": False,
        }
        h.services.llm = _gateway(h, FakeRunner(_cc_result()))
        passed = http.post("/api/settings/model-source/test").json()
        assert passed["ok"] is True
        assert [m["model"] for m in passed["models"]] == [
            "claude-haiku-5-5",
            "claude-sonnet-5-5",
            "claude-opus-5-5",
        ]

        def too_old_for_opus(call: ClaudeCodeCall) -> ClaudeCodeResult:
            if call.model == "claude-opus-5-5":
                raise ClaudeCodeError("does not support this model; version 2.1.280 or newer")
            return _cc_result(stop_reason="refusal" if "sonnet" in call.model else "end_turn")

        h.services.llm = _gateway(h, too_old_for_opus)
        failed = http.post("/api/settings/model-source/test").json()
        assert failed == {
            "ok": False,
            "models": [
                {"model": "claude-haiku-5-5", "ok": True, "error": None},
                {"model": "claude-sonnet-5-5", "ok": False, "error": "the model declined"},
                {
                    "model": "claude-opus-5-5",
                    "ok": False,
                    "error": "connection_test: does not support this model; "
                    "version 2.1.280 or newer",
                },
            ],
        }

    def test_unknown_stored_value_falls_back_to_the_api(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        with session_scope(h.sessions) as session:
            save_model_source(session, "claude_code")
        with session_scope(h.sessions) as session:
            row = session.get(AppSetting, "model_source")
            assert row is not None
            row.value = {"source": "something"}
        with h.sessions() as session:
            assert model_source(session) == "api"
