"""The app's read-only code tools, served to a Claude Code run over MCP.

A run through Claude Code (llm.claude_code) handles its own tool loop, so the tools the chat and
the verifier use are offered to it as an MCP server: a small HTTP server inside the app, on
127.0.0.1, at a random port and a random secret path, alive for one run. Calls go to the same
tool code as with the API (chat.tools.ChatTools), so path checks, size caps and secret masking
apply unchanged, and each call is recorded for the activity log.

It answers JSON-RPC with plain JSON responses (MCP's streamable HTTP transport, without
server-sent events): initialize, tools/list, tools/call and ping.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Final

SERVER_NAME: Final = "repo"
_MAX_BODY: Final = 1_000_000
_PROTOCOL: Final = "2025-06-18"


@dataclass(frozen=True)
class ToolCall:
    name: str
    input: dict[str, Any]
    text: str
    is_error: bool
    summary: str


@dataclass(frozen=True)
class Outcome:
    text: str
    is_error: bool
    summary: str


# Runs one tool by name with its input (chat.tools.ChatTools.run fits).
RunTool = Callable[[str, dict[str, Any]], Any]


def mcp_tools(definitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Messages API tool definitions as MCP tool listings."""
    return [
        {"name": d["name"], "description": d["description"], "inputSchema": d["input_schema"]}
        for d in definitions
    ]


class _Server(ThreadingHTTPServer):
    # Closing waits for requests in flight, so no connection outlives the run.
    daemon_threads = False
    block_on_close = True


class ToolServer:
    """Serves tools for the length of a `with` block. `url` and `allowed` go to the run."""

    def __init__(self, definitions: list[dict[str, Any]], run: RunTool) -> None:
        self._tools = mcp_tools(definitions)
        self._names = {t["name"] for t in self._tools}
        self._run = run
        self._token = secrets.token_urlsafe(24)
        self._lock = threading.Lock()
        self.calls: list[ToolCall] = []
        self._server = _Server(("127.0.0.1", 0), self._handler())
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/mcp/{self._token}"

    @property
    def allowed(self) -> tuple[str, ...]:
        return tuple(f"mcp__{SERVER_NAME}__{name}" for name in sorted(self._names))

    def __enter__(self) -> ToolServer:
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="assay-tool-server", daemon=True
        )
        self._thread.start()
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """One JSON-RPC message; None for a notification, which gets no reply."""
        msg_id = message.get("id")
        if msg_id is None:
            return None
        method = message.get("method")
        params = message.get("params") or {}
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": params.get("protocolVersion") or _PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": self._tools}
        elif method == "tools/call":
            result = self._call(str(params.get("name", "")), params.get("arguments") or {})
        elif method == "ping":
            result = {}
        else:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"unknown method {method!r}"},
            }
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in self._names:
            outcome = Outcome(f"Unknown tool {name!r}.", True, f"unknown tool {name}")
        else:
            ran = self._run(name, dict(arguments))
            outcome = Outcome(str(ran.text), bool(ran.is_error), str(ran.summary))
        with self._lock:
            self.calls.append(
                ToolCall(name, dict(arguments), outcome.text, outcome.is_error, outcome.summary)
            )
        return {"content": [{"type": "text", "text": outcome.text}], "isError": outcome.is_error}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def _reply(self, status: int, body: dict[str, Any] | None = None) -> None:
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                if body is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._reply(405)  # no server-sent event stream

            def do_DELETE(self) -> None:
                self._reply(405)

            def do_POST(self) -> None:
                if self.path != f"/mcp/{server._token}":
                    self._reply(404)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > _MAX_BODY:
                    self._reply(400)
                    return
                try:
                    message = json.loads(self.rfile.read(length))
                except json.JSONDecodeError:
                    self._reply(400)
                    return
                if not isinstance(message, dict):
                    self._reply(400)
                    return
                reply = server.handle(message)
                if reply is None:
                    self._reply(202)
                else:
                    self._reply(200, reply)

        return Handler
