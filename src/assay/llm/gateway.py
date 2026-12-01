"""The single outbound point for Claude requests.

Requests go to the Claude API with the user's Anthropic key, or, when the user chooses it in the
app, through their own installed Claude Code (llm.claude_code). Either way every request passes
through this gateway, which:
- masks secrets in all outbound text (PLAN.md section 2, "Outbound masking") and removes
  invisible characters a PR could use to speak to the model unseen (review.untrusted);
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
from datetime import UTC, datetime
from typing import Any

import anthropic
from sqlalchemy.orm import Session, sessionmaker

from assay.analysis.secret_scan import mask_secrets
from assay.db.engine import session_scope
from assay.db.models import LlmCall
from assay.llm.claude_code import (
    ClaudeCodeCall,
    ClaudeCodeError,
    ClaudeCodeResult,
    UsageLimitError,
)
from assay.llm.claude_code import Runner as ClaudeCodeRunner
from assay.llm.json_repair import repair_object
from assay.llm.pricing import cost_usd
from assay.llm.tool_server import SERVER_NAME, RunTool, ToolCall, ToolServer
from assay.llm.usage_limit import reset_time
from assay.review.untrusted import strip_invisible
from assay.secrets import SecretError


def _outbound(text: str) -> str:
    """Text as it may leave the machine: secrets masked, and invisible characters removed, so a
    PR cannot speak to the model in text the reviewer cannot see (assay.review.untrusted)."""
    return strip_invisible(mask_secrets(text))


FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept `fallbacks: "default"` on the Claude API. Haiku has no server-side fallback.
_SERVER_FALLBACK_MODELS = {
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-fable-5-1",
}
DEFAULT_MAX_RETRIES = 4
API_SOURCE = "api"
CLAUDE_CODE_SOURCE = "claude_code"
SHORT_CACHE_TTL = "5m"
# Claude Code runs are whole processes on the user's plan: fewer at once than API calls.
DEFAULT_CLAUDE_CODE_PARALLEL = 3
# In the error of every call the usage limit stopped, so work it stopped can be told apart
# from work that failed for other reasons, and done again once the limit resets.
USAGE_LIMIT_NOTE = "usage limit reached"


class LlmError(Exception):
    pass


class LimitReachedError(LlmError):
    """The plan's usage limit stopped a Claude Code call; no call starts before `resets_at`."""

    def __init__(self, message: str, resets_at: datetime) -> None:
        super().__init__(message)
        self.resets_at = resets_at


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
    # Repair an answer that is not valid JSON, or is cut off, before giving up (json_repair).
    # Only for answers made of a list of whole items, such as a reviewer's findings.
    repair: bool = False
    # Through Claude Code, send this schema instead, shared with the other calls on the same
    # cached system prompt, and take the answer from one of its fields (SharedSchema).
    shared_schema: SharedSchema | None = None
    # Through Claude Code: keep the prompt cached for Claude Code's default hour rather than
    # five minutes. Only for calls a person may follow up minutes later (chat); an analysis's
    # calls follow each other within seconds, and an hour's cache write costs more.
    long_cache: bool = False


@dataclass(frozen=True)
class SharedSchema:
    """One schema that several Claude Code calls on the same cached system prompt all send.

    Claude Code returns structured output through a tool made from the schema, and tools come
    before the system prompt in the cache, so calls with different schemas share none of it.
    Each call answers in its own field, `key`, which the gateway takes out.
    """

    key: str
    schema: dict[str, Any]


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
    # What json_repair fixed in the answer, or None when it parsed as it was.
    repaired: str | None = None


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
    agent_run_id: int | None = None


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
class ToolTask:
    """A whole tool-using task in one go, for Claude Code, which runs its own tool loop."""

    purpose: str
    model: str
    system: list[SystemBlock]
    prompt: str
    tools: list[dict[str, Any]]
    max_turns: int
    schema: dict[str, Any] | None = None
    effort: str | None = None
    run_id: int | None = None
    agent_run_id: int | None = None
    # Called once, when the answer starts streaming: from then on the system prompt is cached,
    # so sibling tasks started after it read the cache instead of each writing it.
    on_stream_start: Callable[[], None] | None = None
    # As LlmRequest.long_cache.
    long_cache: bool = False
    # Through Claude Code: a stronger model the task may consult before it decides; None for
    # none. The API path ignores it.
    advisor: str | None = None


@dataclass(frozen=True)
class ToolTaskResult:
    # The structured answer when the task had a schema; the final text otherwise.
    data: dict[str, Any] | None
    text: str
    calls: list[ToolCall]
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


def _cache_ttl(long_cache: bool) -> str | None:
    """Claude Code's cache lifetime for a call: its default (an hour on a subscription) when
    asked for, else five minutes."""
    return None if long_cache else SHORT_CACHE_TTL


def supports_server_fallback(model: str) -> bool:
    return model in _SERVER_FALLBACK_MODELS


def _system(blocks: list[SystemBlock]) -> list[dict[str, Any]]:
    system: list[dict[str, Any]] = []
    for block in blocks:
        entry: dict[str, Any] = {"type": "text", "text": _outbound(block.text)}
        if block.cache:
            entry["cache_control"] = {"type": "ephemeral"}
        system.append(entry)
    return system


SHARED_ANSWER = (
    "\n\nGive your answer as the `{key}` field of the structured output, and leave the other "
    "fields out."
)


def _answer_in(data: dict[str, Any], key: str) -> dict[str, Any] | None:
    """The answer in a shared schema's field, or None when that field is missing."""
    answer = data.get(key)
    return answer if isinstance(answer, dict) else None


def claude_code_prompt(blocks: list[SystemBlock], user: str) -> tuple[str, str]:
    """The system prompt and the prompt for a Claude Code run, masked.

    Claude Code caches the system prompt as one piece, so a cache entry is reused only by a
    call whose whole system prompt is the same. The system prompt is therefore the blocks up
    to the last one marked for caching (the shared pack); the blocks after it (an agent's own
    instructions, say) go at the start of the prompt, so calls that share the pack share its
    cache entry. With no block marked, everything stays in the system prompt.
    """
    cut = max((i + 1 for i, block in enumerate(blocks) if block.cache), default=len(blocks))
    system = "\n\n".join(_outbound(block.text) for block in blocks[:cut])
    rest = [_outbound(block.text) for block in blocks[cut:]]
    prompt = _outbound(user)
    if rest:
        prompt = "\n\n".join([*rest, prompt])
    return system, prompt


def _mask_user_content(content: Any) -> Any:  # noqa: ANN401 - API message content
    """Mask text a user message carries: the question and tool results.

    Assistant messages are never touched: they must replay byte for byte, and they only ever
    contain what the model produced from masked input. Masking is idempotent, so content masked
    when it was stored comes out unchanged.
    """
    if isinstance(content, str):
        return _outbound(content)
    masked: list[Any] = []
    for block in content:
        if not isinstance(block, dict):
            masked.append(block)
            continue
        copy = dict(block)
        if copy.get("type") == "text" and isinstance(copy.get("text"), str):
            copy["text"] = _outbound(copy["text"])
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
        "messages": [{"role": "user", "content": _outbound(request.user)}],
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
    def __init__(  # noqa: PLR0913 - the clients, and clocks tests can set
        self,
        client: anthropic.Anthropic | Callable[[], anthropic.Anthropic],
        session_factory: sessionmaker[Session],
        *,
        max_concurrent: int = 4,
        clock: Callable[[], float] = time.monotonic,
        source: Callable[[], str] | None = None,
        claude_code: ClaudeCodeRunner | None = None,
        claude_code_parallel: int = DEFAULT_CLAUDE_CODE_PARALLEL,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`client` may be a factory, called on first use, so the app can start without a key.

        `source` says, at each call, where requests go: "api" (the default) or "claude_code",
        which needs `claude_code`, the runner for the user's Claude Code.
        """
        self._client: anthropic.Anthropic | None = (
            client if isinstance(client, anthropic.Anthropic) else None
        )
        self._client_factory = None if isinstance(client, anthropic.Anthropic) else client
        self._client_lock = threading.Lock()
        self._sessions = session_factory
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._clock = clock
        self._source = source or (lambda: API_SOURCE)
        self._claude_code = claude_code
        self._claude_code_slots = threading.BoundedSemaphore(
            max(1, min(max_concurrent, claude_code_parallel))
        )
        # After Claude Code reports the usage limit, calls fail at once until it resets instead
        # of each starting Claude Code only to be refused: when it resets, and the refusal.
        self._now = now
        self._limit_lock = threading.Lock()
        self._limited: tuple[datetime, str] | None = None
        # The runs whose calls the limit stopped, with its reset time, until the run asks.
        self._limited_runs: dict[int, datetime] = {}

    def uses_claude_code(self) -> bool:
        """Whether requests go through the user's Claude Code rather than the API."""
        return self._source() == CLAUDE_CODE_SOURCE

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
        meta = _CallMeta(request.purpose, request.model, request.run_id, request.agent_run_id)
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
        if self.uses_claude_code():
            return self._claude_code_json(request, meta)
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
        text = _final_text(list(message.content))
        note = None
        if stop == "max_tokens":
            # A cut-off findings list keeps its complete items; anything else is an error.
            repaired = repair_object(text) if request.repair else None
            if repaired is None:
                raise LlmError(f"{request.purpose}: output was cut off at max_tokens")
            data, note = repaired.value, repaired.note
        else:
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                repaired = repair_object(text) if request.repair else None
                if repaired is None:
                    raise LlmError(f"{request.purpose}: response was not valid JSON") from exc
                data, note = repaired.value, repaired.note
        if not isinstance(data, dict):
            raise LlmError(f"{request.purpose}: expected a JSON object")
        return LlmResult(
            data, False, stop, served_by, counted, cost, request_id, call_id=call_id, repaired=note
        )

    # --- through the user's Claude Code ---------------------------------------------------

    def _run_claude_code(
        self, call: ClaudeCodeCall, meta: _CallMeta
    ) -> tuple[ClaudeCodeResult, int]:
        """One Claude Code run under its own concurrency cap, logged either way."""
        if self._claude_code is None:
            raise LlmError("Claude Code is not set up in this app")
        self._raise_if_held(meta)
        started = self._clock()
        with self._claude_code_slots:
            try:
                result = self._claude_code(call)
            except ClaudeCodeError as exc:
                self._log(
                    meta,
                    meta.model,
                    Usage(),
                    0.0,
                    started,
                    None,
                    None,
                    error=str(exc),
                    source=CLAUDE_CODE_SOURCE,
                )
                if isinstance(exc, UsageLimitError):
                    raise self.meet_usage_limit(meta.purpose, meta.run_id, exc) from exc
                raise LlmError(f"{meta.purpose}: {exc}") from exc
        usage = Usage(
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cache_read=result.cache_read,
            cache_write=result.cache_write,
        )
        call_id = self._log(
            meta,
            result.model,
            usage,
            result.cost_usd,
            started,
            result.stop_reason,
            result.session_id,
            source=CLAUDE_CODE_SOURCE,
        )
        return result, call_id

    def meet_usage_limit(
        self, purpose: str, run_id: int | None, exc: UsageLimitError
    ) -> LimitReachedError:
        """Hold calls back until the limit resets, note the run it stopped, and return the
        error to raise."""
        resets_at = reset_time(str(exc), exc.resets_at, now=self._now())
        with self._limit_lock:
            self._limited = (resets_at, str(exc))
            if run_id is not None:
                self._limited_runs[run_id] = resets_at
        return LimitReachedError(f"{purpose}: {USAGE_LIMIT_NOTE}; {exc}", resets_at)

    def _raise_if_held(self, meta: _CallMeta) -> None:
        held = self._held()
        if held is None:
            return
        resets_at, _message = held
        if meta.run_id is not None:
            with self._limit_lock:
                self._limited_runs[meta.run_id] = resets_at
        raise LimitReachedError(
            f"{meta.purpose}: {USAGE_LIMIT_NOTE}; not tried before it resets", resets_at
        )

    def _held(self) -> tuple[datetime, str] | None:
        """The reset time and refusal while calls are held back; None otherwise."""
        with self._limit_lock:
            if self._limited is None:
                return None
            if self._now() >= self._limited[0]:
                self._limited = None
                return None
            return self._limited

    def usage_limit_until(self) -> datetime | None:
        """When the usage limit resets, while it holds calls through Claude Code back."""
        if not self.uses_claude_code():
            return None
        held = self._held()
        return held[0] if held is not None else None

    def usage_limit_met(self, run_id: int) -> datetime | None:
        """When the limit resets, if it stopped one of this run's calls since the last ask."""
        with self._limit_lock:
            return self._limited_runs.pop(run_id, None)

    def _claude_code_json(self, request: LlmRequest, meta: _CallMeta) -> LlmResult:
        system, prompt = claude_code_prompt(request.system, request.user)
        shared = request.shared_schema
        if shared is not None:
            prompt += SHARED_ANSWER.format(key=shared.key)
        call = ClaudeCodeCall(
            model=request.model,
            system=system,
            prompt=prompt,
            schema=shared.schema if shared is not None else request.schema,
            effort=request.effort,
            # Siblings wait for this answer to start: by then the shared system prompt is cached.
            on_start=request.on_stream_start,
            cache_ttl=_cache_ttl(request.long_cache),
        )
        result, call_id = self._run_claude_code(call, meta)
        usage = Usage(
            result.input_tokens, result.output_tokens, result.cache_read, result.cache_write
        )
        if result.stop_reason == "refusal":
            return LlmResult(
                None,
                True,
                result.stop_reason,
                result.model,
                usage,
                result.cost_usd,
                result.session_id,
                call_id=call_id,
            )
        data, note = result.structured, None
        if data is not None and shared is not None:
            data = _answer_in(data, shared.key)
        if data is None:
            # Without a structured answer the JSON may still be in the text, broken.
            repaired = repair_object(result.text) if request.repair else None
            if repaired is None:
                raise LlmError(f"{request.purpose}: Claude Code gave no structured answer")
            data, note = repaired.value, repaired.note
            if shared is not None and isinstance(data.get(shared.key), dict):
                data = data[shared.key]
        return LlmResult(
            data,
            False,
            result.stop_reason,
            result.model,
            usage,
            result.cost_usd,
            result.session_id,
            call_id=call_id,
            repaired=note,
        )

    def run_tool_task(self, task: ToolTask, run_tool: RunTool) -> ToolTaskResult:
        """A tool-using task through Claude Code: the app's tools are served to it over MCP.

        Tool output is masked by the tools themselves (chat.tools), as with the API.
        """
        meta = _CallMeta(task.purpose, task.model, task.run_id, task.agent_run_id)
        system, prompt = claude_code_prompt(task.system, task.prompt)
        with ToolServer(task.tools, run_tool) as server:
            call = ClaudeCodeCall(
                model=task.model,
                system=system,
                prompt=prompt,
                schema=task.schema,
                effort=task.effort,
                # Room for the tool rounds, plus the structured answer.
                max_turns=task.max_turns + 2,
                mcp={"name": SERVER_NAME, "url": server.url},
                allowed_tools=server.allowed,
                on_start=task.on_stream_start,
                cache_ttl=_cache_ttl(task.long_cache),
                advisor=task.advisor,
            )
            result, call_id = self._run_claude_code(call, meta)
            calls = list(server.calls)
        if task.schema is not None and result.structured is None:
            raise LlmError(f"{task.purpose}: Claude Code gave no structured answer")
        return ToolTaskResult(
            data=result.structured,
            text=result.text,
            calls=calls,
            model=result.model,
            usage=Usage(
                result.input_tokens, result.output_tokens, result.cache_read, result.cache_write
            ),
            cost_usd=result.cost_usd,
            call_id=call_id,
        )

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
        source: str = API_SOURCE,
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
                source=source,
            )
            session.add(call)
            session.flush()
            return call.id


def make_anthropic_client(api_key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key, max_retries=DEFAULT_MAX_RETRIES, timeout=900.0)
