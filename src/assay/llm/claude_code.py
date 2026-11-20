"""Model calls through the user's own Claude Code, instead of an Anthropic API key.

Each call is one headless run of the installed `claude` CLI (`claude -p`), signed in with the
user's own Claude subscription. The app never sees or stores those credentials. A run is set up
as a plain model call, isolated from the user's own Claude Code setup:

- the app's system prompt replaces Claude Code's (from a file: packs exceed command-line limits);
- no built-in tools (`--tools ""`), only the MCP servers the app passes (`--strict-mcp-config`),
  project settings only, from an empty working directory (so no CLAUDE.md, hooks or plugins),
  no auto memory and no saved session;
- an API key in the environment would take precedence over the login, so it is removed.

Output is streamed JSON; the final `result` event carries the structured output, the usage and
Claude Code's own cost estimate (for a subscription, a measure of usage rather than a bill).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

# Variables that would make Claude Code use an API key instead of the user's login.
_KEY_VARIABLES: Final = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
DEFAULT_TIMEOUT_SECONDS: Final = 900.0
_ERROR_CHARS: Final = 1000


class ClaudeCodeError(Exception):
    pass


@dataclass(frozen=True)
class ClaudeCodeCall:
    model: str
    system: str
    prompt: str
    schema: dict[str, Any] | None = None
    effort: str | None = None
    # Structured output is returned through a tool call, so even a plain call takes two turns.
    max_turns: int = 3
    # An MCP server for the app's own tools ({"name": ..., "url": ...}), and the tools allowed.
    mcp: dict[str, str] | None = None
    allowed_tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClaudeCodeResult:
    structured: dict[str, Any] | None
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read: int
    cache_write: int
    cost_usd: float
    stop_reason: str | None
    session_id: str | None
    # Every streamed event, for callers that want the transcript (tool calls and results).
    events: list[dict[str, Any]] = field(default_factory=list)


Runner = Callable[[ClaudeCodeCall], ClaudeCodeResult]


@dataclass(frozen=True)
class ClaudeCode:
    """Runs `claude -p`. `command` is how to start Claude Code (normally just `claude`)."""

    work_dir: Path
    command: tuple[str, ...] = ("claude",)
    timeout: float = DEFAULT_TIMEOUT_SECONDS

    def arguments(
        self, call: ClaudeCodeCall, system_file: Path, mcp_file: Path | None
    ) -> list[str]:
        args = [
            *self.command,
            "-p",
            "--model",
            call.model,
            "--system-prompt-file",
            str(system_file),
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            "",
            "--setting-sources",
            "project",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--max-turns",
            str(call.max_turns),
        ]
        if call.effort:
            args += ["--effort", call.effort]
        if call.schema is not None:
            args += ["--json-schema", json.dumps(call.schema)]
        if mcp_file is not None:
            args += ["--mcp-config", str(mcp_file)]
        if call.allowed_tools:
            args += ["--allowedTools", ",".join(call.allowed_tools)]
        return args

    def environment(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _KEY_VARIABLES}
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        return env

    def __call__(self, call: ClaudeCodeCall) -> ClaudeCodeResult:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        stem = secrets.token_hex(8)
        system_file = self.work_dir / f"{stem}.system.txt"
        mcp_file = self.work_dir / f"{stem}.mcp.json" if call.mcp else None
        system_file.write_text(call.system, encoding="utf-8")
        if mcp_file is not None and call.mcp is not None:
            config = {"mcpServers": {call.mcp["name"]: {"type": "http", "url": call.mcp["url"]}}}
            mcp_file.write_text(json.dumps(config), encoding="utf-8")
        try:
            completed = subprocess.run(  # noqa: S603 - a fixed command; no shell
                self.arguments(call, system_file, mcp_file),
                input=call.prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self.environment(),
                cwd=self.work_dir,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ClaudeCodeError(
                "Claude Code is not installed or not on PATH; install it and sign in with "
                "`claude`, or switch the model source back to an Anthropic API key"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ClaudeCodeError(f"Claude Code did not finish within {self.timeout:.0f}s") from exc
        finally:
            system_file.unlink(missing_ok=True)
            if mcp_file is not None:
                mcp_file.unlink(missing_ok=True)
        return parse_output(completed.stdout, completed.returncode, completed.stderr, call.model)


def parse_output(stdout: str, returncode: int, stderr: str, model: str) -> ClaudeCodeResult:
    """Read the streamed events of one run. Raises ClaudeCodeError when it did not succeed."""
    events: list[dict[str, Any]] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    final = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if final is None:
        detail = (stderr.strip() or stdout.strip() or f"exit code {returncode}")[-_ERROR_CHARS:]
        raise ClaudeCodeError(f"Claude Code returned no result: {detail}")
    if final.get("is_error") or final.get("subtype") not in (None, "success"):
        detail = str(final.get("result") or final.get("subtype") or "unknown error")
        status = final.get("api_error_status")
        prefix = f"Claude Code failed (HTTP {status})" if status else "Claude Code failed"
        raise ClaudeCodeError(f"{prefix}: {detail[:_ERROR_CHARS]}")
    usage = final.get("usage") or {}
    structured = final.get("structured_output")
    return ClaudeCodeResult(
        structured=structured if isinstance(structured, dict) else None,
        text=str(final.get("result") or ""),
        model=_served_model(final, model),
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cache_read=int(usage.get("cache_read_input_tokens") or 0),
        cache_write=int(usage.get("cache_creation_input_tokens") or 0),
        cost_usd=float(final.get("total_cost_usd") or 0.0),
        stop_reason=final.get("stop_reason"),
        session_id=final.get("session_id"),
        events=events,
    )


def _served_model(final: dict[str, Any], requested: str) -> str:
    """The model that did the work. Claude Code also makes small calls of its own."""
    usage = final.get("modelUsage")
    if not isinstance(usage, dict) or not usage or requested in usage:
        return requested
    return str(max(usage, key=lambda name: int((usage[name] or {}).get("outputTokens") or 0)))
