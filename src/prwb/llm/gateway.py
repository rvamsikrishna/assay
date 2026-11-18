"""The single outbound point for Claude requests.

Every request passes through `LlmGateway.complete_json`, which:
- masks secrets in all outbound text (PLAN.md section 2, "Outbound masking");
- holds a global cap on concurrent calls; the SDK retries rate limits and overloads with backoff;
- asks for structured JSON output and validates it is JSON;
- enables server-side refusal fallbacks where the model supports them;
- logs every call, with tokens and cost, to `llm_calls`.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import anthropic
from sqlalchemy.orm import Session, sessionmaker

from prwb.analysis.secret_scan import mask_secrets
from prwb.db.engine import session_scope
from prwb.db.models import LlmCall
from prwb.llm.pricing import cost_usd
from prwb.secrets import SecretError

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept `fallbacks: "default"` on the Claude API. Haiku has no server-side fallback.
_SERVER_FALLBACK_MODELS = {
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-fable-5-1",
}
DEFAULT_MAX_RETRIES = 4


class LlmError(Exception):
    pass


@dataclass(frozen=True)
class SystemBlock:
    text: str
    cache: bool = False


@dataclass(frozen=True)
class LlmRequest:
    purpose: str
    model: str
    system: list[SystemBlock]
    user: str
    schema: dict[str, Any]
    max_tokens: int = 16000
    effort: str | None = None
    run_id: int | None = None
    agent_run_id: int | None = None
    # Called once, when the response starts streaming: from then on its cache entry is readable.
    on_stream_start: Callable[[], None] | None = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0


@dataclass(frozen=True)
class LlmResult:
    data: dict[str, Any] | None
    refused: bool
    stop_reason: str | None
    model: str
    usage: Usage
    cost_usd: float
    request_id: str | None = None
    refusal_category: str | None = None
    call_id: int | None = None


@dataclass(frozen=True)
class ToolTurnRequest:
    """One turn of a tool-using conversation. `messages` is the full history so far."""

    purpose: str
    model: str
    system: list[SystemBlock]
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    max_tokens: int = 16000
    effort: str | None = None
    # False forces a final answer (tool_choice none) when the tool budget is spent.
    allow_tools: bool = True
    run_id: int | None = None
    # When set, the final text answer must match this JSON schema.
    schema: dict[str, Any] | None = None
    on_stream_start: Callable[[], None] | None = None


@dataclass(frozen=True)
class ToolTurnResult:
    # The assistant content exactly as received, so it can be replayed unchanged.
    content: list[dict[str, Any]]
    stop_reason: str | None
    refused: bool
    refusal_category: str | None
    model: str
    usage: Usage
    cost_usd: float
    call_id: int | None


@dataclass(frozen=True)
class _CallMeta:
    purpose: str
    model: str
    run_id: int | None
    agent_run_id: int | None


@dataclass(frozen=True)
class _Response:
    message: Any
    usage: Usage
    cost: float
    stop_reason: str | None
    request_id: str | None
    call_id: int


def supports_server_fallback(model: str) -> bool:
    return model in _SERVER_FALLBACK_MODELS


def _system(blocks: list[SystemBlock]) -> list[dict[str, Any]]:
    system: list[dict[str, Any]] = []
    for block in blocks:
        entry: dict[str, Any] = {"type": "text", "text": mask_secrets(block.text)}
        if block.cache:
            entry["cache_control"] = {"type": "ephemeral"}
        system.append(entry)
    return system


def _mask_user_content(content: Any) -> Any:  # noqa: ANN401 - API message content
    """Mask text a user message carries: the question and tool results.

    Assistant messages are never touched: they must replay byte for byte, and they only ever
    contain what the model produced from masked input. Masking is idempotent, so content masked
    when it was stored comes out unchanged.
    """
    if isinstance(content, str):
        return mask_secrets(content)
    masked: list[Any] = []
    for block in content:
        if not isinstance(block, dict):
            masked.append(block)
            continue
        copy = dict(block)
        if copy.get("type") == "text" and isinstance(copy.get("text"), str):
            copy["text"] = mask_secrets(copy["text"])
        elif copy.get("type") == "tool_result":
            copy["content"] = _mask_user_content(copy.get("content", ""))
        masked.append(copy)
    return masked


def build_tool_params(request: ToolTurnRequest) -> dict[str, Any]:
    """Parameters for a tool turn, with every outbound user text masked."""
    messages = [
        {**m, "content": _mask_user_content(m["content"])} if m.get("role") == "user" else m
        for m in request.messages
    ]
    params: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "system": _system(request.system),
        "messages": messages,
        "tools": request.tools,
        # Caches the growing conversation as well as the system blocks.
        "cache_control": {"type": "ephemeral"},
    }
    if not request.allow_tools:
        params["tool_choice"] = {"type": "none"}
    output_config: dict[str, Any] = {}
    if request.effort:
        output_config["effort"] = request.effort
    if request.schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": request.schema}
    if output_config:
        params["output_config"] = output_config
    if supports_server_fallback(request.model):
        params["betas"] = [FALLBACK_BETA]
        params["fallbacks"] = "default"
    return params


def build_params(request: LlmRequest) -> dict[str, Any]:
    """Request parameters, with every outbound text masked."""
    system = _system(request.system)
    output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": request.schema}}
    if request.effort:
        output_config["effort"] = request.effort
    params: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": mask_secrets(request.user)}],
        "output_config": output_config,
    }
    if supports_server_fallback(request.model):
        params["betas"] = [FALLBACK_BETA]
        params["fallbacks"] = "default"
    return params


def _final_text(content: list[Any]) -> str:
    """Text after the last fallback block: earlier text belongs to a model that declined."""
    start = 0
    for index, block in enumerate(content):
        if getattr(block, "type", None) == "fallback":
            start = index + 1
    return "".join(
        block.text for block in content[start:] if getattr(block, "type", None) == "text"
    )


class LlmGateway:
    def __init__(
        self,
        client: anthropic.Anthropic | Callable[[], anthropic.Anthropic],
        session_factory: sessionmaker[Session],
        *,
        max_concurrent: int = 4,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`client` may be a factory, called on first use, so the app can start without a key."""
        self._client: anthropic.Anthropic | None = (
            client if isinstance(client, anthropic.Anthropic) else None
        )
        self._client_factory = None if isinstance(client, anthropic.Anthropic) else client
        self._client_lock = threading.Lock()
        self._sessions = session_factory
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._clock = clock

    def _get_client(self) -> anthropic.Anthropic:
        with self._client_lock:
            if self._client is None:
                if self._client_factory is None:  # pragma: no cover - set in __init__
                    raise LlmError("no Anthropic client configured")
                try:
                    self._client = self._client_factory()
                except SecretError as exc:
                    raise LlmError(str(exc)) from exc
            return self._client

    def _call(
        self,
        params: dict[str, Any],
        meta: _CallMeta,
        on_stream_start: Callable[[], None] | None = None,
    ) -> _Response:
        """Send one request under the concurrency cap and log it, success or failure."""
        client = self._get_client()
        started = self._clock()
        with self._slots:
            try:
                with client.beta.messages.stream(**params) as stream:
                    if on_stream_start is not None:
                        # The first event means the server has started answering; the rest of
                        # the stream is read by get_final_message.
                        for _event in stream:
                            on_stream_start()
                            break
                    message = stream.get_final_message()
                    request_id = stream.request_id
            except anthropic.APIError as exc:
                self._log(meta, meta.model, Usage(), 0.0, started, None, None, error=str(exc))
                raise LlmError(f"{meta.purpose}: {type(exc).__name__}: {exc}") from exc

        usage = message.usage
        counted = Usage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read=usage.cache_read_input_tokens or 0,
            cache_write=usage.cache_creation_input_tokens or 0,
        )
        cost = cost_usd(
            message.model,
            input_tokens=counted.input_tokens,
            output_tokens=counted.output_tokens,
            cache_read=counted.cache_read,
            cache_write=counted.cache_write,
        )
        stop = message.stop_reason
        call_id = self._log(meta, message.model, counted, cost, started, stop, request_id)
        return _Response(message, counted, cost, stop, request_id, call_id)

    def complete_tools(self, request: ToolTurnRequest) -> ToolTurnResult:
        """One model turn that may ask for tools. The caller runs them and calls again."""
        meta = _CallMeta(request.purpose, request.model, request.run_id, None)
        response = self._call(build_tool_params(request), meta, request.on_stream_start)
        message = response.message
        refused = response.stop_reason == "refusal"
        details = getattr(message, "stop_details", None) if refused else None
        return ToolTurnResult(
            content=[block.model_dump(mode="json", exclude_none=True) for block in message.content],
            stop_reason=response.stop_reason,
            refused=refused,
            refusal_category=getattr(details, "category", None) if details is not None else None,
            model=message.model,
            usage=response.usage,
            cost_usd=response.cost,
            call_id=response.call_id,
        )

    def complete_json(self, request: LlmRequest) -> LlmResult:
        meta = _CallMeta(request.purpose, request.model, request.run_id, request.agent_run_id)
        response = self._call(build_params(request), meta, request.on_stream_start)
        message, counted, cost = response.message, response.usage, response.cost
        served_by, stop, request_id = message.model, response.stop_reason, response.request_id
        call_id = response.call_id

        if stop == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None) if details is not None else None
            return LlmResult(
                None, True, stop, served_by, counted, cost, request_id, category, call_id=call_id
            )
        if stop == "max_tokens":
            raise LlmError(f"{request.purpose}: output was cut off at max_tokens")
        text = _final_text(list(message.content))
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LlmError(f"{request.purpose}: response was not valid JSON") from exc
        if not isinstance(data, dict):
            raise LlmError(f"{request.purpose}: expected a JSON object")
        return LlmResult(data, False, stop, served_by, counted, cost, request_id, call_id=call_id)

    def _log(  # noqa: PLR0913 - one row, many columns
        self,
        request: _CallMeta,
        model: str,
        usage: Usage,
        cost: float,
        started: float,
        stop_reason: str | None,
        request_id: str | None,
        *,
        error: str | None = None,
    ) -> int:
        with session_scope(self._sessions) as session:
            call = LlmCall(
                run_id=request.run_id,
                agent_run_id=request.agent_run_id,
                purpose=request.purpose,
                model=model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read,
                cache_write_tokens=usage.cache_write,
                cost_usd=cost,
                duration_ms=int((self._clock() - started) * 1000),
                stop_reason=stop_reason,
                request_id=request_id,
                error=error[:2000] if error else None,
            )
            session.add(call)
            session.flush()
            return call.id


def make_anthropic_client(api_key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key, max_retries=DEFAULT_MAX_RETRIES, timeout=900.0)
