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
A caller can ask to hear when the model's answer starts (`on_start`): from then on its prompt is
in the cache, so calls that share the system prompt can start and read it instead of each
writing it again.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

# Variables that would make Claude Code use an API key instead of the user's login.
_KEY_VARIABLES: Final = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
DEFAULT_TIMEOUT_SECONDS: Final = 900.0
_ERROR_CHARS: Final = 1000
_TOO_MANY_REQUESTS: Final = 429
# How much of an event line to look at for its type: the type comes first in Claude Code's events.
_EVENT_HEAD_CHARS: Final = 120


class ClaudeCodeError(Exception):
    pass


class UsageLimitError(ClaudeCodeError):
    """Claude said no for now (HTTP 429): the plan's usage limit, or too many requests.

    `resets_at` is the `resetsAt` of the run's last rate-limit event, if it had one: newer
    Claude Code versions report the limit's reset that way (llm.usage_limit reads it).
    """

    def __init__(self, message: str, resets_at: object = None) -> None:
        super().__init__(message)
        self.resets_at = resets_at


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
    # Called once when the model's answer starts streaming, when the prompt is cached.
    on_start: Callable[[], None] | None = field(default=None, compare=False)
    # How long Claude Code keeps the prompt cached ("5m" or "1h"); None keeps its default,
    # which on a subscription is an hour. An hour's cache write costs twice the input price,
    # five minutes' a quarter more, so calls whose siblings start within minutes ask for 5m.
    cache_ttl: str | None = None
    # A model the run may consult before it decides (Claude Code's advisor tool); None for none.
    advisor: str | None = None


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
        if call.advisor:
            args += ["--advisor", call.advisor]
        if call.schema is not None:
            args += ["--json-schema", json.dumps(call.schema)]
        if mcp_file is not None:
            args += ["--mcp-config", str(mcp_file)]
        if call.allowed_tools:
            args += ["--allowedTools", ",".join(call.allowed_tools)]
        if call.on_start is not None:
            # Streams the answer's events, so the start of the answer can be seen.
            args.append("--include-partial-messages")
        return args

    def environment(self, cache_ttl: str | None = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _KEY_VARIABLES}
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        if cache_ttl is not None:
            env["CLAUDE_CODE_PROMPT_CACHE_TTL"] = cache_ttl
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
            stdout, returncode, stderr = self._run(
                self.arguments(call, system_file, mcp_file),
                call.prompt,
                call.on_start,
                self.environment(call.cache_ttl),
            )
        finally:
            system_file.unlink(missing_ok=True)
            if mcp_file is not None:
                mcp_file.unlink(missing_ok=True)
        return parse_output(stdout, returncode, stderr, call.model)

    def _run(
        self,
        args: list[str],
        prompt: str,
        on_start: Callable[[], None] | None,
        env: dict[str, str],
    ) -> tuple[str, int, str]:
        """Run Claude Code, reading its events as they come. Returns stdout, the exit code
        and stderr. stderr goes to a file so a chatty run cannot fill a pipe and stall."""
        with tempfile.TemporaryFile() as errors:
            try:
                process = subprocess.Popen(  # noqa: S603 - a fixed command; no shell
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    cwd=self.work_dir,
                )
            except FileNotFoundError as exc:
                raise ClaudeCodeError(
                    "Claude Code is not installed or not on PATH; install it and sign in with "
                    "`claude`, or switch the model source back to an Anthropic API key"
                ) from exc
            timed_out = threading.Event()

            def stop() -> None:
                timed_out.set()
                process.kill()

            lines: list[str] = []
            # The context manager closes the pipes and waits for the process.
            with process:
                timer = threading.Timer(self.timeout, stop)
                timer.start()
                writer = threading.Thread(target=_write_prompt, args=(process, prompt), daemon=True)
                writer.start()
                started = False
                try:
                    for line in process.stdout or ():
                        if not started and on_start is not None and _answer_started(line):
                            started = True
                            on_start()
                        if not _is_stream_event(line):
                            lines.append(line)
                    returncode = process.wait()
                finally:
                    timer.cancel()
                    writer.join(timeout=5)
            if timed_out.is_set():
                raise ClaudeCodeError(f"Claude Code did not finish within {self.timeout:.0f}s")
            errors.seek(0)
            stderr = errors.read().decode("utf-8", errors="replace")
        return "".join(lines), returncode, stderr


def _write_prompt(process: subprocess.Popen[str], prompt: str) -> None:
    """The prompt goes in on stdin, from a thread so a large one cannot block reading stdout."""
    if process.stdin is None:  # pragma: no cover - set by stdin=PIPE
        return
    try:
        process.stdin.write(prompt)
        process.stdin.close()
    except (BrokenPipeError, OSError):
        # The process ended early; its exit code and output say why.
        pass


def _is_stream_event(line: str) -> bool:
    """A partial-message event: the answer as it streams. Only the finished events are kept."""
    return '"stream_event"' in line[:_EVENT_HEAD_CHARS]


def _answer_started(line: str) -> bool:
    if not _is_stream_event(line):
        return False
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return False
    inner = event.get("event") if isinstance(event, dict) else None
    return isinstance(inner, dict) and inner.get("type") == "message_start"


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
        message = f"{prefix}: {detail[:_ERROR_CHARS]}"
        if status == _TOO_MANY_REQUESTS:
            raise UsageLimitError(message, _resets_at(events))
        raise ClaudeCodeError(message)
    usage = final.get("usage") or {}
    advisor_in, advisor_out = _advisor_tokens(usage)
    structured = final.get("structured_output")
    return ClaudeCodeResult(
        structured=structured if isinstance(structured, dict) else None,
        text=str(final.get("result") or ""),
        model=_served_model(final, model),
        input_tokens=int(usage.get("input_tokens") or 0) + advisor_in,
        output_tokens=int(usage.get("output_tokens") or 0) + advisor_out,
        cache_read=int(usage.get("cache_read_input_tokens") or 0),
        cache_write=int(usage.get("cache_creation_input_tokens") or 0),
        cost_usd=float(final.get("total_cost_usd") or 0.0),
        stop_reason=final.get("stop_reason"),
        session_id=final.get("session_id"),
        events=events,
    )


def _resets_at(events: list[dict[str, Any]]) -> object:
    """The `resetsAt` of the last rate-limit event, as given; None without one."""
    for event in reversed(events):
        if event.get("type") != "rate_limit_event":
            continue
        info = event.get("rate_limit_info")
        for source in (info if isinstance(info, dict) else {}, event):
            if source.get("resetsAt") is not None:
                return source["resetsAt"]
    return None


def _advisor_tokens(usage: dict[str, Any]) -> tuple[int, int]:
    """The advisor's input and output tokens. The usage totals count the model that did the
    work; each advisor consultation is an iteration of its own, its input never cached."""
    iterations = usage.get("iterations")
    if not isinstance(iterations, list):
        return 0, 0
    advice = [i for i in iterations if isinstance(i, dict) and i.get("type") == "advisor_message"]
    return (
        sum(int(i.get("input_tokens") or 0) for i in advice),
        sum(int(i.get("output_tokens") or 0) for i in advice),
    )


def _served_model(final: dict[str, Any], requested: str) -> str:
    """The model that did the work. Claude Code also makes small calls of its own."""
    usage = final.get("modelUsage")
    if not isinstance(usage, dict) or not usage or requested in usage:
        return requested
    return str(max(usage, key=lambda name: int((usage[name] or {}).get("outputTokens") or 0)))
