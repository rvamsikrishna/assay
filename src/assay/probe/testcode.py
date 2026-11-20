"""A probe as a unit test the author can keep, and as a review comment (Phase 5, step 8).

The test checks what you expected, so a probe that failed gives a test that fails until the code
is fixed; with nothing expected, it pins what the run did. Python gets pytest with
unittest.mock, TypeScript gets Vitest.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

_IDENTIFIER: Final = re.compile(r"[^A-Za-z0-9_]+")
_TS_EXTENSION: Final = re.compile(r"\.(?:d\.)?[cm]?[jt]sx?$")


def _test_name(function: str, label: str) -> str:
    words = _IDENTIFIER.sub("_", f"{function.rsplit('.', maxsplit=1)[-1]} {label}".lower()).strip(
        "_"
    )
    return f"test_{words or 'probe'}"[:80]


def _expected(request: dict[str, Any], result: dict[str, Any] | None) -> dict[str, Any]:
    """What the test asserts: your expectation, or else what the run did."""
    expect = dict(request.get("expect") or {})
    if expect.get("kind") in ("returns", "raises"):
        return expect
    if result is None:
        return {"kind": "any"}
    value = result.get("value") or {}
    if result.get("status") == "returned" and value.get("has_json"):
        return {"kind": "returns", "value": value.get("json"), "observed": True}
    if result.get("status") == "raised" and result.get("exception"):
        return {"kind": "raises", "type": result["exception"]["type"], "observed": True}
    return {"kind": "any"}


# Python.


def _py_value(value: Any) -> str:  # noqa: ANN401 - JSON
    if isinstance(value, dict) and set(value) == {"$expr"}:
        return str(value["$expr"])
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_py_value(k)}: {_py_value(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_py_value(v) for v in value) + "]"
    return repr(value)


def _py_module(path: str) -> str:
    stem = path.removesuffix(".py").removesuffix("/__init__")
    parts = stem.split("/")
    if parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]
    return ".".join(parts)


def _py_error(name: str) -> tuple[str, str | None]:
    """The error class as written in the test, and the import it needs."""
    if "." in name:
        module, _, cls = name.rpartition(".")
        return cls, f"from {module} import {cls}"
    return name, None


def _py_patches(module: str, stubs: list[dict[str, Any]], imports: set[str]) -> list[str]:
    """`mock.patch` calls for the stubs; whole packages faked through sys.modules first."""
    whole = [s for s in stubs if s["behaviour"] == "fake" and "." not in s["target"]]
    patches: list[str] = []
    if whole:
        fakes = ", ".join(f'"{s["target"]}": mock.MagicMock()' for s in whole)
        patches.append(f'mock.patch.dict("sys.modules", {{{fakes}}})')
    for stub in stubs:
        if stub in whole:
            continue
        target = stub["target"] if "." in stub["target"] else f"{module}.{stub['target']}"
        if stub["behaviour"] == "return":
            patches.append(f'mock.patch("{target}", return_value={_py_value(stub["value"])})')
        elif stub["behaviour"] == "raise":
            error = stub.get("value") or {}
            cls, needed = _py_error(str(error.get("type", "Exception")))
            if needed:
                imports.add(needed)
            message = repr(str(error.get("message", "")))
            patches.append(f'mock.patch("{target}", side_effect={cls}({message}))')
        else:
            patches.append(f'mock.patch("{target}")')
    return patches


def _py_call(request: dict[str, Any]) -> tuple[str, str]:
    """The call as Python, and the name to import for it."""
    function = str(request["function"])
    owner, _, method = function.rpartition(".")
    args = [_py_value(a) for a in request.get("args") or []]
    args += [f"{k}={_py_value(v)}" for k, v in (request.get("kwargs") or {}).items()]
    if not owner:
        return f"{function}({', '.join(args)})", function
    receiver = request.get("receiver")
    instance = _py_value(receiver) if receiver else f"{owner}()"
    return f"{instance}.{method}({', '.join(args)})", owner


def _py_assertion(expected: dict[str, Any], call: str, imports: set[str]) -> list[str]:
    if expected["kind"] == "raises":
        cls, needed = _py_error(str(expected["type"]))
        if needed:
            imports.add(needed)
        return [f"with pytest.raises({cls}):", f"    {call}"]
    if expected["kind"] == "returns":
        return [f"assert {call} == {_py_value(expected['value'])}"]
    return [call]


def python_test(request: dict[str, Any], result: dict[str, Any] | None, label: str) -> str:
    module = _py_module(str(request["path"]))
    imports = {"from unittest import mock", "import pytest"}
    patches = _py_patches(module, list(request.get("stubs") or []), imports)
    call, name = _py_call(request)
    expected = _expected(request, result)
    # Imported inside the test, so a faked package is in place first.
    body = [f"from {module} import {name}", "", *_py_assertion(expected, call, imports)]

    lines = [*sorted(imports), "", ""]
    lines.append(f"def {_test_name(str(request['function']), label)}():")
    if expected.get("observed"):
        lines.append("    # Pins what the probe saw; change it if that was wrong.")
    indent = "    "
    if patches:
        lines.append(f"    with {patches[0]}" + (", \\" if len(patches) > 1 else ":"))
        for index, patch in enumerate(patches[1:], start=1):
            last = index == len(patches) - 1
            lines.append(f"            {patch}" + (":" if last else ", \\"))
        indent = "        "
    lines += [f"{indent}{line}" if line else "" for line in body]
    return "\n".join(lines) + "\n"


# TypeScript.


def _ts_value(value: Any) -> str:  # noqa: ANN401 - JSON
    if isinstance(value, dict) and set(value) == {"$expr"}:
        return str(value["$expr"])
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(k)}: {_ts_value(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(_ts_value(v) for v in value) + "]"
    return json.dumps(value)


def _ts_module(path: str) -> str:
    return "./" + _TS_EXTENSION.sub("", path)


def _ts_mock(stub: dict[str, Any]) -> str:
    module, _, export = str(stub["target"]).partition("#")
    is_file = "/" in module and "." in module.rsplit("/", 1)[-1]
    specifier = _ts_module(module) if is_file else module
    if not export:
        return f'vi.mock("{specifier}");'
    if stub["behaviour"] == "return":
        fake = f"vi.fn().mockReturnValue({_ts_value(stub['value'])})"
    elif stub["behaviour"] == "raise":
        error = stub.get("value") or {}
        message = json.dumps(str(error.get("message", "")))
        name = json.dumps(str(error.get("type", "Error")))
        fake = f"vi.fn(() => {{ throw Object.assign(new Error({message}), {{ name: {name} }}); }})"
    else:
        fake = "vi.fn()"
    return (
        f'vi.mock("{specifier}", async (original) => ({{\n'
        f"  ...(await original<object>()),\n"
        f"  {export}: {fake},\n"
        f"}}));"
    )


def typescript_test(request: dict[str, Any], result: dict[str, Any] | None, label: str) -> str:
    function = str(request["function"])
    owner, _, method = function.rpartition(".")
    lines = ['import { expect, it, vi } from "vitest";', ""]
    lines.append(f'import {{ {owner or function} }} from "{_ts_module(str(request["path"]))}";')
    mocks = [_ts_mock(stub) for stub in request.get("stubs") or []]
    if mocks:
        lines += ["", *mocks]
    args = [_ts_value(a) for a in request.get("args") or []]
    if request.get("kwargs"):
        args.append(_ts_value(request["kwargs"]))
    receiver = request.get("receiver")
    instance = _ts_value(receiver) if receiver else f"new {owner}()"
    callee = f"{instance}.{method}" if owner else function
    call = f"{callee}({', '.join(args)})"
    expected = _expected(request, result)
    lines += ["", f"it({json.dumps(label or function)}, async () => {{"]
    if expected.get("observed"):
        lines.append("  // Pins what the probe saw; change it if that was wrong.")
    if expected["kind"] == "raises":
        kind = json.dumps(str(expected["type"]).split(".")[-1])
        lines.append(f"  await expect(async () => {call}).rejects.toThrow(")
        lines.append(f"    expect.objectContaining({{ name: {kind} }}),")
        lines.append("  );")
    elif expected["kind"] == "returns":
        lines.append(f"  expect(await {call}).toEqual({_ts_value(expected['value'])});")
    else:
        lines.append(f"  await {call};")
    lines.append("});")
    return "\n".join(lines) + "\n"


def unit_test(request: dict[str, Any], result: dict[str, Any] | None, label: str) -> str:
    if request.get("language") == "python":
        return python_test(request, result, label)
    return typescript_test(request, result, label)


# A review comment.


def call_text(request: dict[str, Any]) -> str:
    render = _py_value if request.get("language") == "python" else _ts_value
    args = [render(a) for a in request.get("args") or []]
    args += [f"{k}={render(v)}" for k, v in (request.get("kwargs") or {}).items()]
    text = f"{request['function']}({', '.join(args)})"
    return text if len(text) <= 300 else text[:300] + "…"


def outcome_text(result: dict[str, Any] | None) -> str:
    if result is None:
        return "did not run"
    status = result.get("status")
    if status == "returned":
        return f"returned `{(result.get('value') or {}).get('repr', '')}`"
    if status == "timeout":
        return "did not finish in time"
    error = result.get("exception") or {}
    words = f"`{error.get('type', 'an error')}"
    words += f": {error['message']}`" if error.get("message") else "`"
    where = error.get("where")
    if where:
        words += f" at `{where['path']}:{where['line']}`"
    return f"raised {words}" if status == "raised" else f"failed before the call with {words}"


def comment_body(
    request: dict[str, Any], result: dict[str, Any] | None, reasons: list[str], label: str
) -> str:
    fence = "python" if request.get("language") == "python" else "ts"
    lines = [f"Calling `{call_text(request)}` {outcome_text(result)}."]
    if reasons:
        lines += ["", *[f"- {reason}" for reason in reasons]]
    stubs = request.get("stubs") or []
    if stubs:
        names = ", ".join(f"`{s['target']}`" for s in stubs)
        lines += ["", f"(Run with these stubbed: {names}.)"]
    lines += [
        "",
        "<details><summary>A test that shows it</summary>",
        "",
        f"```{fence}",
        unit_test(request, result, label).rstrip("\n"),
        "```",
        "",
        "</details>",
    ]
    return "\n".join(lines)
