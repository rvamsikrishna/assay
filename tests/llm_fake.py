"""A fake Anthropic Messages API speaking real server-sent events, for the actual SDK to parse."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2


@dataclass
class Reply:
    """One canned response. `blocks` are (type, text) content blocks."""

    blocks: list[tuple[str, str]]
    model: str = "claude-sonnet-5-5"
    stop_reason: str = "end_turn"
    input_tokens: int = 1000
    output_tokens: int = 200
    cache_read: int = 0
    cache_write: int = 0
    status: int = 200
    error_type: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    stop_details: dict[str, Any] | None = None

    @classmethod
    def json(cls, data: dict[str, Any], **kwargs: Any) -> Reply:
        return cls(blocks=[("text", json.dumps(data))], **kwargs)

    @classmethod
    def error(cls, status: int, error_type: str, **kwargs: Any) -> Reply:
        return cls(blocks=[], status=status, error_type=error_type, **kwargs)


def _event(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


def sse_body(reply: Reply) -> str:
    usage = {
        "input_tokens": reply.input_tokens,
        "output_tokens": 1,
        "cache_read_input_tokens": reply.cache_read,
        "cache_creation_input_tokens": reply.cache_write,
    }
    parts = [
        _event(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_test",
                    "type": "message",
                    "role": "assistant",
                    "model": reply.model,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": usage,
                },
            },
        )
    ]
    for index, (block_type, text) in enumerate(reply.blocks):
        if block_type == "text":
            start: dict[str, Any] = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": text}
        elif block_type == "thinking":
            start = {"type": "thinking", "thinking": "", "signature": ""}
            delta = {"type": "thinking_delta", "thinking": text}
        elif block_type == "tool_use":
            # text is JSON: {"id", "name", "input"}; the input streams as partial JSON.
            call = json.loads(text)
            start = {"type": "tool_use", "id": call["id"], "name": call["name"], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(call["input"])}
        else:  # fallback marker
            start = {
                "type": "fallback",
                "from": {"model": "claude-sonnet-5-5"},
                "to": {"model": text},
                "trigger": {"type": "refusal", "category": "cyber"},
            }
            delta = None
        parts.append(
            _event(
                "content_block_start",
                {"type": "content_block_start", "index": index, "content_block": start},
            )
        )
        if delta is not None:
            parts.append(
                _event(
                    "content_block_delta",
                    {"type": "content_block_delta", "index": index, "delta": delta},
                )
            )
        parts.append(_event("content_block_stop", {"type": "content_block_stop", "index": index}))
    message_delta: dict[str, Any] = {
        "type": "message_delta",
        "delta": {"stop_reason": reply.stop_reason, "stop_sequence": None},
        "usage": {"output_tokens": reply.output_tokens},
    }
    if reply.stop_details is not None:
        message_delta["delta"]["stop_details"] = reply.stop_details
    parts.append(_event("message_delta", message_delta))
    parts.append(_event("message_stop", {"type": "message_stop"}))
    return "".join(parts)


class FakeAnthropic:
    """Serves replies chosen by `responder(request_json)`, or from a queue."""

    def __init__(self, responder: Callable[[dict[str, Any]], Reply] | None = None) -> None:
        self.responder = responder
        self.queue: list[Reply] = []
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.lock = threading.Lock()
        self.in_flight = 0
        self.max_in_flight = 0
        self.delay: Callable[[], None] | None = None

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        with self.lock:
            self.requests.append(body)
            self.headers.append(dict(request.headers))
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay is not None:
                self.delay()
            with self.lock:
                reply = self.queue.pop(0) if self.queue else None
            if reply is None:
                if self.responder is None:
                    raise AssertionError("no reply queued")
                reply = self.responder(body)
            if reply.status != 200:
                return httpx2.Response(
                    reply.status,
                    json={"type": "error", "error": {"type": reply.error_type, "message": "x"}},
                    headers=reply.headers,
                )
            return httpx2.Response(
                200,
                text=sse_body(reply),
                headers={
                    "content-type": "text/event-stream",
                    "request-id": "req_test",
                    **reply.headers,
                },
            )
        finally:
            with self.lock:
                self.in_flight -= 1

    def client(self, max_retries: int = 0) -> anthropic.Anthropic:
        return anthropic.Anthropic(
            api_key="sk-ant-test",
            max_retries=max_retries,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self.handle)),
        )
