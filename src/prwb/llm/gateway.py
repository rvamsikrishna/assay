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
from dataclasses import dataclass, field
from typing import Any

import anthropic
from sqlalchemy.orm import Session, sessionmaker

from prwb.analysis.secret_scan import mask_secrets
from prwb.db.engine import session_scope
from prwb.db.models import LlmCall
from prwb.llm.pricing import cost_usd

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
    extra: dict[str, Any] = field(default_factory=dict)


def supports_server_fallback(model: str) -> bool:
    return model in _SERVER_FALLBACK_MODELS


def build_params(request: LlmRequest) -> dict[str, Any]:
    """Request parameters, with every outbound text masked."""
    system: list[dict[str, Any]] = []
    for block in request.system:
        entry: dict[str, Any] = {"type": "text", "text": mask_secrets(block.text)}
        if block.cache:
            entry["cache_control"] = {"type": "ephemeral"}
        system.append(entry)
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
        client: anthropic.Anthropic,
        session_factory: sessionmaker[Session],
        *,
        max_concurrent: int = 4,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._sessions = session_factory
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._clock = clock

    def complete_json(self, request: LlmRequest) -> LlmResult:
        params = build_params(request)
        started = self._clock()
        with self._slots:
            try:
                with self._client.beta.messages.stream(**params) as stream:
                    message = stream.get_final_message()
                    request_id = stream.request_id
            except anthropic.APIError as exc:
                self._log(request, request.model, Usage(), 0.0, started, None, None, error=str(exc))
                raise LlmError(f"{request.purpose}: {type(exc).__name__}: {exc}") from exc

        usage = message.usage
        counted = Usage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read=usage.cache_read_input_tokens or 0,
            cache_write=usage.cache_creation_input_tokens or 0,
        )
        served_by = message.model
        cost = cost_usd(
            served_by,
            input_tokens=counted.input_tokens,
            output_tokens=counted.output_tokens,
            cache_read=counted.cache_read,
            cache_write=counted.cache_write,
        )
        stop = message.stop_reason
        self._log(request, served_by, counted, cost, started, stop, request_id)

        if stop == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None) if details is not None else None
            return LlmResult(None, True, stop, served_by, counted, cost, request_id, category)
        if stop == "max_tokens":
            raise LlmError(f"{request.purpose}: output was cut off at max_tokens")
        text = _final_text(list(message.content))
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LlmError(f"{request.purpose}: response was not valid JSON") from exc
        if not isinstance(data, dict):
            raise LlmError(f"{request.purpose}: expected a JSON object")
        return LlmResult(data, False, stop, served_by, counted, cost, request_id)

    def _log(  # noqa: PLR0913 - one row, many columns
        self,
        request: LlmRequest,
        model: str,
        usage: Usage,
        cost: float,
        started: float,
        stop_reason: str | None,
        request_id: str | None,
        *,
        error: str | None = None,
    ) -> None:
        with session_scope(self._sessions) as session:
            session.add(
                LlmCall(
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
            )


def make_anthropic_client(api_key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key, max_retries=DEFAULT_MAX_RETRIES, timeout=900.0)
