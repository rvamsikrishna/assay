"""The probe protocol (PLAN.md section 6, "The probe protocol").

The app sends a harness in the sandbox one JSON request on stdin and reads one JSON result from
stdout, so the app never needs to understand the target language. The harness captures what the
probed code prints itself, and writes the result as a single line starting with RESULT_MARKER,
so stray output from native code or child processes cannot be mistaken for it.

Everything that comes back is untrusted: it was produced by code from the PR. `read_result`
keeps only known fields, of the right types, capped in size, with secrets masked.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from assay.analysis.secret_scan import mask_secrets

PROTOCOL_VERSION: Final = 1
RESULT_MARKER: Final = "\x1eassay-probe-result "

STATUSES: Final = ("returned", "raised", "timeout", "crashed")
BEHAVIOURS: Final = ("return", "raise", "fake")
STEP_KINDS: Final = ("call", "line", "return", "exception")

MAX_TEXT: Final = 20_000
MAX_VALUE_TEXT: Final = 2_000
MAX_CALLS: Final = 200
MAX_BLOCKED: Final = 50
MAX_STEPS: Final = 5_000
MAX_JSON_BYTES: Final = 200_000

Behaviour = Literal["return", "raise", "fake"]


@dataclass(frozen=True)
class Limits:
    """Fixed by the app, never by a plugin. The time limit covers loading and the call."""

    seconds: float = 30.0
    memory_mb: int = 1024
    processes: int = 256
    cpus: float = 2.0
    tmp_mb: int = 128
    max_steps: int = MAX_STEPS
    max_value_chars: int = MAX_VALUE_TEXT
    max_output_chars: int = MAX_TEXT
    # A line hit more often than this is counted rather than recorded, so loops stay readable.
    line_repeat: int = 20

    def to_json(self) -> dict[str, Any]:
        return {
            "seconds": self.seconds,
            "max_steps": self.max_steps,
            "max_value_chars": self.max_value_chars,
            "max_output_chars": self.max_output_chars,
            "line_repeat": self.line_repeat,
        }


DEFAULT_LIMITS: Final = Limits()


@dataclass(frozen=True)
class Stub:
    """A stand-in for something outside the function: where to patch it and how it behaves.

    `target` is language-specific: a dotted name where the code uses it (`app.notify.send`) or
    a whole package (`firebase_admin`) in Python, `path#export` or a package name in TypeScript.
    `value` is the JSON value to return for "return", {"type", "message"} for "raise", and
    ignored for "fake", which records calls and returns more fakes.
    """

    target: str
    behaviour: Behaviour = "fake"
    value: Any = None

    def to_json(self) -> dict[str, Any]:
        return {"target": self.target, "behaviour": self.behaviour, "value": self.value}

    @staticmethod
    def from_json(raw: Any) -> Stub:  # noqa: ANN401 - stored or posted JSON
        if not isinstance(raw, dict):
            raise TypeError("a stub must be an object")
        target = str(raw.get("target") or "").strip()
        if not target or len(target) > 300:
            raise ValueError("a stub needs a target of at most 300 characters")
        behaviour = raw.get("behaviour", "fake")
        if behaviour not in BEHAVIOURS:
            raise ValueError(f"unknown stub behaviour {behaviour!r}")
        value = raw.get("value")
        if behaviour == "raise":
            value = raise_value(value)
        return Stub(target, behaviour, value)


def raise_value(value: Any) -> dict[str, str]:  # noqa: ANN401 - JSON
    """The error a "raise" stub throws: a type name and a message."""
    if isinstance(value, str):
        return {"type": value.strip() or "Exception", "message": ""}
    if isinstance(value, dict):
        kind = str(value.get("type") or "Exception").strip() or "Exception"
        return {"type": kind[:200], "message": str(value.get("message") or "")[:1000]}
    return {"type": "Exception", "message": ""}


@dataclass(frozen=True)
class ProbeRequest:
    """One call. Argument values are JSON; {"$expr": "..."} is evaluated in the sandbox."""

    language: str
    path: str
    function: str
    args: list[Any] = field(default_factory=list)
    kwargs: dict[str, Any] = field(default_factory=dict)
    # How to build the instance for a method, as {"$expr": "..."}; None tries a no-argument
    # constructor.
    receiver: Any = None
    stubs: tuple[Stub, ...] = ()
    trace: bool = False
    limits: Limits = DEFAULT_LIMITS

    def to_json(self) -> str:
        return json.dumps(
            {
                "protocol": PROTOCOL_VERSION,
                "language": self.language,
                "path": self.path,
                "function": self.function,
                "args": self.args,
                "kwargs": self.kwargs,
                "receiver": self.receiver,
                "stubs": [s.to_json() for s in self.stubs],
                "trace": self.trace,
                "limits": self.limits.to_json(),
            }
        )


def _text(value: Any, limit: int) -> str:  # noqa: ANN401 - untrusted JSON
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    if len(text) > limit:
        text = text[:limit] + f"\n… ({len(text) - limit} more characters)"
    return mask_secrets(text)


def _int(value: Any) -> int | None:  # noqa: ANN401 - untrusted JSON
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _where(raw: Any) -> dict[str, Any] | None:  # noqa: ANN401 - untrusted JSON
    if not isinstance(raw, dict):
        return None
    path, line = raw.get("path"), _int(raw.get("line"))
    if not isinstance(path, str) or not path or line is None:
        return None
    return {"path": _text(path, 500), "line": line}


def _json_value(raw: Any) -> tuple[bool, Any]:  # noqa: ANN401 - untrusted JSON
    """The value as JSON when it fits; masked by round-tripping through its text form."""
    try:
        text = json.dumps(raw, allow_nan=False)
    except (TypeError, ValueError):
        return False, None
    if len(text) > MAX_JSON_BYTES:
        return False, None
    masked = mask_secrets(text)
    return True, json.loads(masked) if masked != text else raw


def _value(raw: Any) -> dict[str, Any] | None:  # noqa: ANN401 - untrusted JSON
    if not isinstance(raw, dict):
        return None
    has_json, value = _json_value(raw.get("json")) if raw.get("has_json") is True else (False, None)
    return {
        "repr": _text(raw.get("repr"), MAX_VALUE_TEXT),
        "type": _text(raw.get("type"), 200),
        "has_json": has_json,
        "json": value,
    }


def _exception(raw: Any) -> dict[str, Any] | None:  # noqa: ANN401 - untrusted JSON
    if not isinstance(raw, dict):
        return None
    return {
        "type": _text(raw.get("type"), 200) or "Error",
        "message": _text(raw.get("message"), MAX_VALUE_TEXT),
        "traceback": _text(raw.get("traceback"), MAX_TEXT),
        "where": _where(raw.get("where")),
    }


def _calls(raw: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - untrusted JSON
    calls: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or len(calls) >= MAX_CALLS:
            continue
        calls.append(
            {
                "stub": _text(item.get("stub"), 300),
                "call": _text(item.get("call"), MAX_VALUE_TEXT),
            }
        )
    return calls


def _blocked(raw: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - untrusted JSON
    blocked: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or len(blocked) >= MAX_BLOCKED:
            continue
        entry = {
            "host": _text(item.get("host"), 300),
            "port": _int(item.get("port")),
            "via": _text(item.get("via"), 100),
            "where": _where(item.get("where")),
            "function": _text(item.get("function"), 200),
        }
        if entry not in blocked:
            blocked.append(entry)
    return blocked


def _values(raw: Any) -> dict[str, str]:  # noqa: ANN401 - untrusted JSON
    if not isinstance(raw, dict):
        return {}
    return {
        _text(name, 100): _text(value, MAX_VALUE_TEXT)
        for name, value in list(raw.items())[:50]
        if isinstance(name, str)
    }


def _trace(raw: Any) -> dict[str, Any] | None:  # noqa: ANN401 - untrusted JSON
    if not isinstance(raw, dict):
        return None
    steps: list[dict[str, Any]] = []
    raw_steps = raw.get("steps")
    for item in raw_steps if isinstance(raw_steps, list) else []:
        if len(steps) >= MAX_STEPS:
            break
        if not isinstance(item, dict) or item.get("kind") not in STEP_KINDS:
            continue
        where = _where(item)
        if where is None:
            continue
        step: dict[str, Any] = {
            "kind": item["kind"],
            **where,
            "function": _text(item.get("function"), 200),
            "depth": max(0, _int(item.get("depth")) or 0),
            "values": _values(item.get("values")),
        }
        if "value" in item:
            step["value"] = _text(item.get("value"), MAX_VALUE_TEXT)
        steps.append(step)
    collapsed: list[dict[str, Any]] = []
    raw_collapsed = raw.get("collapsed")
    for item in raw_collapsed if isinstance(raw_collapsed, list) else []:
        where = _where(item)
        count = _int(item.get("count")) if isinstance(item, dict) else None
        if where is not None and count is not None and len(collapsed) < 500:
            collapsed.append({**where, "count": count})
    return {
        "steps": steps,
        "truncated": raw.get("truncated") is True or len(steps) >= MAX_STEPS,
        "collapsed": collapsed,
    }


def _last_result_line(stdout: str) -> dict[str, Any] | None:
    # Not splitlines(): it treats the marker's record separator as a line break.
    for raw in reversed(stdout.split("\n")):
        line = raw.rstrip("\r")
        if line.startswith(RESULT_MARKER):
            try:
                data = json.loads(line[len(RESULT_MARKER) :])
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
    return None


def crashed(message: str, *, stderr: str = "", duration_ms: int = 0) -> dict[str, Any]:
    return {
        "protocol": PROTOCOL_VERSION,
        "status": "crashed",
        "phase": "start",
        "value": None,
        "exception": {"type": "Crash", "message": message, "traceback": "", "where": None},
        "stdout": "",
        "stderr": _text(stderr[-MAX_TEXT:], MAX_TEXT),
        "duration_ms": duration_ms,
        "calls": [],
        "blocked": [],
        "trace": None,
    }


def read_result(
    stdout: str, stderr: str, *, exit_code: int, timed_out: bool, duration_ms: int
) -> dict[str, Any]:
    """The result of a run, from the harness's output. Never raises on bad output."""
    if timed_out:
        result = crashed("The call did not finish in time.", stderr=stderr, duration_ms=duration_ms)
        result["status"] = "timeout"
        result["exception"] = None
        return result
    data = _last_result_line(stdout)
    if data is None:
        message = f"The harness stopped without a result (exit code {exit_code})."
        return crashed(message, stderr=stderr, duration_ms=duration_ms)
    if data.get("protocol") != PROTOCOL_VERSION:
        return crashed(
            f"The harness speaks protocol {data.get('protocol')!r}, not {PROTOCOL_VERSION}.",
            stderr=stderr,
            duration_ms=duration_ms,
        )
    status = data.get("status") if data.get("status") in STATUSES else "crashed"
    return {
        "protocol": PROTOCOL_VERSION,
        "status": status,
        "phase": "load" if data.get("phase") == "load" else "call",
        "value": _value(data.get("value")) if status == "returned" else None,
        "exception": _exception(data.get("exception")),
        "stdout": _text(data.get("stdout"), MAX_TEXT),
        "stderr": _text(data.get("stderr") or stderr[-MAX_TEXT:], MAX_TEXT),
        "duration_ms": _int(data.get("duration_ms")) or duration_ms,
        "calls": _calls(data.get("calls")),
        "blocked": _blocked(data.get("blocked")),
        "trace": _trace(data.get("trace")),
    }


# What you expect a probe to do: {"kind": "any" | "returns" | "raises", "value": ...,
# "type": "...", "calls": [{"stub": "...", "times": n}]}.
EXPECT_KINDS: Final = ("any", "returns", "raises")


def check_expect(raw: Any) -> dict[str, Any]:  # noqa: ANN401 - posted JSON
    if raw is None:
        return {"kind": "any", "calls": []}
    if not isinstance(raw, dict) or raw.get("kind", "any") not in EXPECT_KINDS:
        raise ValueError("expect.kind must be any, returns or raises")
    expect: dict[str, Any] = {"kind": raw.get("kind", "any"), "calls": []}
    if expect["kind"] == "returns":
        expect["value"] = raw.get("value")
    if expect["kind"] == "raises":
        kind = str(raw.get("type") or "").strip()
        if not kind:
            raise ValueError("say which error is expected")
        expect["type"] = kind[:200]
    for item in raw.get("calls") or []:
        if not isinstance(item, dict) or not str(item.get("stub") or "").strip():
            raise ValueError("each expected call needs a stub")
        times = item.get("times")
        if not isinstance(times, int) or isinstance(times, bool) or not 0 <= times <= 10_000:
            raise ValueError("each expected call needs a count from 0")
        expect["calls"].append({"stub": str(item["stub"]).strip(), "times": times})
    return expect


def _same(actual: Any, expected: Any) -> bool:  # noqa: ANN401 - JSON values
    if isinstance(actual, bool) or isinstance(expected, bool):
        both = isinstance(actual, bool) and isinstance(expected, bool)
        return both and actual is expected
    if isinstance(actual, int | float) and isinstance(expected, int | float):
        return math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-12)
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _same(a, e) for a, e in zip(actual, expected, strict=True)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _same(actual[k], expected[k]) for k in actual
        )
    return bool(actual == expected)


def _count(result: dict[str, Any], stub: str) -> int:
    """Calls to a stub, or to something inside a faked package (`pkg.messaging.send(...)`)."""
    return sum(
        1
        for call in result.get("calls", [])
        if call.get("stub") == stub
        or str(call.get("call", "")).startswith(stub + "(")
        or str(call.get("call", "")).startswith(stub.replace("#", ".") + "(")
    )


def judge(result: dict[str, Any], expect: dict[str, Any]) -> tuple[str | None, list[str]]:
    """Pass or fail against what you expected, with the reasons; None when nothing was expected."""
    reasons: list[str] = []
    checked = False
    kind = expect.get("kind", "any")
    status = result.get("status")
    if kind == "returns":
        checked = True
        value = result.get("value") or {}
        if status != "returned":
            reasons.append(f"Expected a return value, but the call {_status_words(result)}.")
        elif value.get("has_json"):
            if not _same(value.get("json"), expect.get("value")):
                shown = json.dumps(expect.get("value"))
                reasons.append(f"Expected {shown}, got {value.get('repr')}.")
        elif value.get("repr") != str(expect.get("value")):
            reasons.append(f"Expected {expect.get('value')!s}, got {value.get('repr')}.")
    elif kind == "raises":
        checked = True
        wanted = str(expect.get("type"))
        raised = (result.get("exception") or {}).get("type", "")
        if status != "raised":
            reasons.append(f"Expected {wanted}, but the call {_status_words(result)}.")
        elif not _same_error(raised, wanted):
            reasons.append(f"Expected {wanted}, got {raised}.")
    for call in expect.get("calls", []):
        checked = True
        made = _count(result, call["stub"])
        if made != call["times"]:
            reasons.append(
                f"Expected {call['stub']} to be called {_times(call['times'])}; "
                f"it was called {_times(made)}."
            )
    if not checked:
        return None, []
    return ("fail" if reasons else "pass"), reasons


def _same_error(raised: str, wanted: str) -> bool:
    return raised == wanted or raised.endswith("." + wanted) or wanted.endswith("." + raised)


def _times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


def _status_words(result: dict[str, Any]) -> str:
    status = result.get("status")
    if status == "returned":
        return "returned " + str((result.get("value") or {}).get("repr", ""))
    if status == "raised":
        return "raised " + str((result.get("exception") or {}).get("type", "an error"))
    if status == "timeout":
        return "timed out"
    return "crashed"
