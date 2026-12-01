"""A stand-in for the `claude` CLI, for tests of llm.claude_code and llm.tool_server.

It records how it was started (arguments, stdin, the system prompt file, the MCP config and
the environment) in `fake_claude_call.json` in its working directory, and prints stream-json
events like `claude -p --output-format stream-json --verbose`.

With an MCP config it acts as an MCP client: it initializes, lists the tools and calls the
tool named in FAKE_CLAUDE_TOOL (JSON: {"name": ..., "arguments": ...}), returning the tool's
text as the answer. FAKE_CLAUDE_MODE picks a failure: "error" (an error result), "silent" (no
result event), "exit" (exit code 1 with a message on stderr), "sleep" (hangs) or "limit" (the
plan's usage limit, worded as FAKE_CLAUDE_LIMIT says, after a rate-limit event whose `resetsAt` is
FAKE_CLAUDE_RESETS_AT when set).
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any


def _arg(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


def _post(url: str, message: dict[str, Any]) -> dict[str, Any] | None:
    request = urllib.request.Request(  # noqa: S310 - a local test server
        url,
        data=json.dumps(message).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        body = response.read()
    return json.loads(body) if body else None


def main() -> int:
    args = sys.argv[1:]
    prompt = sys.stdin.read()
    system_file = _arg(args, "--system-prompt-file")
    mcp_file = _arg(args, "--mcp-config")
    record: dict[str, Any] = {
        "args": args,
        "prompt": prompt,
        "system": Path(system_file).read_text(encoding="utf-8") if system_file else None,
        "mcp": json.loads(Path(mcp_file).read_text(encoding="utf-8")) if mcp_file else None,
        "env": {
            key: os.environ.get(key)
            for key in (
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_AUTH_TOKEN",
                "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
                "CLAUDE_CODE_PROMPT_CACHE_TTL",
            )
        },
        "cwd": str(Path.cwd()),
    }
    Path("fake_claude_call.json").write_text(json.dumps(record), encoding="utf-8")
    mode = os.environ.get("FAKE_CLAUDE_MODE", "")
    if mode == "exit":
        sys.stderr.write("error: not logged in\n")
        return 1
    if mode == "sleep":
        time.sleep(60)
    if mode == "silent":
        return 0

    events: list[dict[str, Any]] = [{"type": "system", "subtype": "init"}]
    if "--include-partial-messages" in args:
        # The answer as it streams, as `--include-partial-messages` prints it.
        events += [
            {"type": "stream_event", "event": {"type": "message_start", "message": {}}},
            {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0}},
        ]
    answer = "plain answer"
    if record["mcp"]:
        server = next(iter(record["mcp"]["mcpServers"].values()))
        url = server["url"]
        _post(url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        _post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = _post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) or {}
        record["tools"] = [t["name"] for t in listed["result"]["tools"]]
        Path("fake_claude_call.json").write_text(json.dumps(record), encoding="utf-8")
        wanted = json.loads(os.environ.get("FAKE_CLAUDE_TOOL", "{}"))
        if wanted:
            called = (
                _post(
                    url,
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": wanted},
                )
                or {}
            )
            answer = called["result"]["content"][0]["text"]
            events.append(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "tool_use", "id": "t1", "name": "mcp__repo__" + wanted["name"]}
                        ]
                    },
                }
            )
    structured = (
        json.loads(os.environ["FAKE_CLAUDE_STRUCTURED"]) if "--json-schema" in args else None
    )
    if mode == "limit":
        resets_at = os.environ.get("FAKE_CLAUDE_RESETS_AT")
        if resets_at:
            events.append(
                {
                    "type": "rate_limit_event",
                    "rate_limit_info": {"status": "rejected", "resetsAt": int(resets_at)},
                }
            )
        events.append(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "api_error_status": 429,
                "result": os.environ.get("FAKE_CLAUDE_LIMIT", "You've hit your limit"),
            }
        )
    elif mode == "error":
        events.append(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "api_error_status": 429,
                "result": "usage limit reached",
            }
        )
    else:
        events.append(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": answer,
                "structured_output": structured,
                "stop_reason": "end_turn",
                "session_id": "session-1",
                "total_cost_usd": 0.0123,
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 20,
                    "cache_read_input_tokens": 30,
                    "cache_creation_input_tokens": 40,
                },
                "modelUsage": {_arg(args, "--model") or "m": {"outputTokens": 20}},
            }
        )
    sys.stdout.write("not json, ignored\n")
    for event in events:
        sys.stdout.write(json.dumps(event) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
