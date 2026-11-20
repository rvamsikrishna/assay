from __future__ import annotations

import dataclasses
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anthropic
import pytest
from sqlalchemy.orm import Session, sessionmaker

from assay.db.engine import make_engine, make_session_factory, migrate
from assay.db.models import LlmCall
from assay.llm.gateway import (
    FALLBACK_BETA,
    LlmError,
    LlmGateway,
    LlmRequest,
    SystemBlock,
    ToolTurnRequest,
    build_params,
    build_tool_params,
    make_anthropic_client,
    supports_server_fallback,
)
from assay.llm.pricing import UNKNOWN_PRICE, cost_usd, price_for
from assay.secrets import SecretMissingError
from tests.llm_fake import FakeAnthropic, Reply

SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}
GH_TOKEN = "ghp_" + "A1b2C3d4E5" * 4


@pytest.fixture
def sessions(tmp_path: Path) -> sessionmaker[Session]:
    # A file database: the gateway logs from several threads, as the worker pool does.
    engine = make_engine(tmp_path / "db.sqlite3")
    migrate(engine)
    return make_session_factory(engine)


def _request(**overrides: object) -> LlmRequest:
    values: dict[str, object] = {
        "purpose": "test",
        "model": "claude-sonnet-5-5",
        "system": [SystemBlock("shared context", cache=True), SystemBlock("agent prompt")],
        "user": "Review it.",
        "schema": SCHEMA,
        "effort": "high",
        "run_id": None,
    }
    values.update(overrides)
    return LlmRequest(**values)  # type: ignore[arg-type]


def _calls(sessions: sessionmaker[Session]) -> list[LlmCall]:
    with sessions() as session:
        return list(session.query(LlmCall).order_by(LlmCall.id))


class TestBuildParams:
    def test_shape(self) -> None:
        params = build_params(_request())
        assert params["system"] == [
            {"type": "text", "text": "shared context", "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": "agent prompt"},
        ]
        assert params["output_config"] == {
            "format": {"type": "json_schema", "schema": SCHEMA},
            "effort": "high",
        }
        assert params["betas"] == [FALLBACK_BETA]
        assert params["fallbacks"] == "default"
        assert "thinking" not in params

    def test_haiku_has_no_server_fallback(self) -> None:
        params = build_params(_request(model="claude-haiku-5-5", effort=None))
        assert "fallbacks" not in params
        assert "betas" not in params
        assert "effort" not in params["output_config"]

    def test_masks_every_outbound_text(self) -> None:
        params = build_params(
            _request(system=[SystemBlock(f"diff has {GH_TOKEN}")], user=f"and {GH_TOKEN}")
        )
        assert GH_TOKEN not in str(params)
        assert "[REDACTED GitHub token]" in params["system"][0]["text"]
        assert "[REDACTED GitHub token]" in params["messages"][0]["content"]

    def test_supports_server_fallback(self) -> None:
        assert supports_server_fallback("claude-opus-5-5")
        assert not supports_server_fallback("claude-haiku-5-5")


class TestGateway:
    def test_parses_json_and_logs_cost(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic()
        fake.queue.append(
            Reply(
                blocks=[("thinking", ""), ("text", '{"answer": "yes"}')],
                input_tokens=100,
                output_tokens=50,
                cache_read=1000,
                cache_write=2000,
            )
        )
        result = LlmGateway(fake.client(), sessions).complete_json(_request(run_id=None))
        assert result.data == {"answer": "yes"}
        assert not result.refused
        assert result.usage.cache_read == 1000
        expected = cost_usd(
            "claude-sonnet-5-5",
            input_tokens=100,
            output_tokens=50,
            cache_read=1000,
            cache_write=2000,
        )
        assert result.cost_usd == expected
        (call,) = _calls(sessions)
        assert (call.purpose, call.model, call.cache_write_tokens, call.stop_reason) == (
            "test",
            "claude-sonnet-5-5",
            2000,
            "end_turn",
        )
        assert call.cost_usd == expected
        assert call.request_id == "req_test"
        sent = fake.requests[0]
        assert sent["fallbacks"] == "default"
        assert fake.headers[0]["anthropic-beta"] == FALLBACK_BETA

    def test_uses_text_after_fallback(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic()
        fake.queue.append(
            Reply(
                blocks=[
                    ("text", '{"answer": "par'),
                    ("fallback", "claude-opus-4-8"),
                    ("text", '{"answer": "ok"}'),
                ],
                model="claude-opus-4-8",
            )
        )
        result = LlmGateway(fake.client(), sessions).complete_json(_request())
        assert result.data == {"answer": "ok"}
        assert result.model == "claude-opus-4-8"
        assert _calls(sessions)[0].model == "claude-opus-4-8"

    def test_refusal(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic()
        fake.queue.append(
            Reply(
                blocks=[],
                stop_reason="refusal",
                stop_details={"type": "refusal", "category": "cyber", "explanation": None},
            )
        )
        result = LlmGateway(fake.client(), sessions).complete_json(_request())
        assert result.refused
        assert result.data is None
        assert result.refusal_category == "cyber"
        assert _calls(sessions)[0].stop_reason == "refusal"

    @pytest.mark.parametrize(
        ("reply", "message"),
        [
            (Reply(blocks=[("text", "{")], stop_reason="max_tokens"), "cut off"),
            (Reply(blocks=[("text", "not json")]), "not valid JSON"),
            (Reply(blocks=[("text", "[1, 2]")]), "expected a JSON object"),
        ],
    )
    def test_bad_output(self, sessions: sessionmaker[Session], reply: Reply, message: str) -> None:
        fake = FakeAnthropic()
        fake.queue.append(reply)
        with pytest.raises(LlmError, match=message):
            LlmGateway(fake.client(), sessions).complete_json(_request())
        assert len(_calls(sessions)) == 1

    def test_api_error_is_logged(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic()
        fake.queue.append(Reply.error(400, "invalid_request_error"))
        with pytest.raises(LlmError, match="BadRequestError"):
            LlmGateway(fake.client(), sessions).complete_json(_request())
        (call,) = _calls(sessions)
        assert call.error is not None
        assert call.cost_usd == 0

    def test_rate_limit_is_retried_by_the_sdk(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic()
        fake.queue += [
            Reply.error(429, "rate_limit_error", headers={"retry-after-ms": "1"}),
            Reply.error(529, "overloaded_error", headers={"retry-after-ms": "1"}),
            Reply.json({"answer": "finally"}),
        ]
        result = LlmGateway(fake.client(max_retries=4), sessions).complete_json(_request())
        assert result.data == {"answer": "finally"}
        assert len(fake.requests) == 3

    def test_concurrency_cap(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic(responder=lambda _body: Reply.json({"answer": "x"}))
        fake.delay = lambda: time.sleep(0.05)
        gateway = LlmGateway(fake.client(), sessions, max_concurrent=2)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _i: gateway.complete_json(_request()), range(6)))
        assert all(r.data == {"answer": "x"} for r in results)
        assert fake.max_in_flight == 2
        assert len(_calls(sessions)) == 6

    def test_records_run_ids(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic(responder=lambda _body: Reply.json({"answer": "x"}))
        LlmGateway(fake.client(), sessions).complete_json(_request(purpose="summary"))
        assert _calls(sessions)[0].purpose == "summary"

    def test_lazy_client_factory(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic(responder=lambda _body: Reply.json({"answer": "x"}))
        made: list[int] = []

        def factory() -> anthropic.Anthropic:
            made.append(1)
            return fake.client()

        gateway = LlmGateway(factory, sessions)
        assert made == []
        gateway.complete_json(_request())
        gateway.complete_json(_request())
        assert made == [1]

    def test_missing_key_becomes_llm_error(self, sessions: sessionmaker[Session]) -> None:
        def factory() -> anthropic.Anthropic:
            raise SecretMissingError("Anthropic API key is not set")

        with pytest.raises(LlmError, match="not set"):
            LlmGateway(factory, sessions).complete_json(_request())

    def test_result_carries_call_id(self, sessions: sessionmaker[Session]) -> None:
        fake = FakeAnthropic(responder=lambda _body: Reply.json({"answer": "x"}))
        result = LlmGateway(fake.client(), sessions).complete_json(_request())
        assert result.call_id == _calls(sessions)[0].id

    def test_stream_start_is_signalled_once_and_the_answer_is_complete(
        self, sessions: sessionmaker[Session]
    ) -> None:
        fake = FakeAnthropic()
        fake.queue.append(
            Reply(blocks=[("thinking", ""), ("text", '{"answer": "yes"}')], output_tokens=7)
        )
        started: list[int] = []
        request = _request(on_stream_start=lambda: started.append(len(_calls(sessions))))
        result = LlmGateway(fake.client(), sessions).complete_json(request)
        # Signalled while streaming, before the call was finished and logged.
        assert started == [0]
        assert result.data == {"answer": "yes"}
        assert result.usage.output_tokens == 7

    def test_tool_turn_with_a_schema_and_stream_start(
        self, sessions: sessionmaker[Session]
    ) -> None:
        fake = FakeAnthropic(responder=lambda _body: Reply.json({"status": "ok"}))
        started: list[bool] = []
        request = ToolTurnRequest(
            purpose="verify",
            model="claude-opus-5-5",
            system=[SystemBlock("s")],
            messages=[{"role": "user", "content": "q"}],
            tools=[],
            effort="medium",
            schema={"type": "object"},
            on_stream_start=lambda: started.append(True),
        )
        LlmGateway(fake.client(), sessions).complete_tools(request)
        assert fake.requests[0]["output_config"] == {
            "effort": "medium",
            "format": {"type": "json_schema", "schema": {"type": "object"}},
        }
        assert started == [True]
        plain = build_tool_params(dataclasses.replace(request, effort=None, schema=None))
        assert "output_config" not in plain

    def test_default_client(self) -> None:
        client = make_anthropic_client("sk-ant-x")
        assert client.max_retries == 4


class TestPricing:
    def test_sonnet(self) -> None:
        # 1M input at $2, 1M output at $10, 1M cache read at $0.20, 1M cache write at $2.50
        assert cost_usd(
            "claude-sonnet-5-5",
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            cache_read=1_000_000,
            cache_write=1_000_000,
        ) == pytest.approx(14.70)

    def test_haiku_long_context_tier(self) -> None:
        short = cost_usd(
            "claude-haiku-5-5", input_tokens=100_000, output_tokens=0, cache_read=0, cache_write=0
        )
        long = cost_usd(
            "claude-haiku-5-5", input_tokens=100_001, output_tokens=0, cache_read=0, cache_write=0
        )
        assert short == pytest.approx(0.01)
        assert long == pytest.approx(100_001 * 0.50 / 1_000_000)

    def test_unknown_model_is_costed_high(self) -> None:
        assert price_for("claude-mystery") is UNKNOWN_PRICE
