"""The conformance kit: checks every adapter and backend must pass (PLAN.md section 6).

Plugin authors run it against their plugin, and the app's own tests run it against the
built-in ones, which keeps the protocol honest:

    from assay.probe.conformance import run_conformance
    for check in run_conformance(MyAdapter(), DockerBackend(), Path("scratch")):
        print(check)

or `assay probe check` for everything installed. Checks that need real isolation (network and
writes blocked by the sandbox, not only by the harness) are skipped for a backend that says it
is not isolated, which only tests use.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from assay.probe.plugins import LanguageAdapter, SandboxBackend, SandboxError
from assay.probe.protocol import DEFAULT_LIMITS, ProbeRequest, Stub
from assay.probe.runner import Prepared, call, prepare


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""
    skipped: bool = False

    def __str__(self) -> str:
        mark = "skip" if self.skipped else ("ok" if self.ok else "FAIL")
        return f"[{mark}] {self.name}" + (f": {self.detail}" if self.detail else "")


class _FixtureFiles:
    def __init__(self, files: dict[str, bytes]) -> None:
        self._files = files

    def read(self, path: str) -> bytes | None:
        return self._files.get(path)

    def exists(self, path: str) -> bool:
        return path in self._files


Result = dict[str, Any]


def _exception_type(result: Result) -> str:
    return str((result.get("exception") or {}).get("type", ""))


def _value(result: Result) -> Any:  # noqa: ANN401 - JSON
    return (result.get("value") or {}).get("json")


def run_conformance(
    adapter: LanguageAdapter, backend: SandboxBackend, work_dir: Path
) -> list[Check]:
    fixture = adapter.conformance_fixture()
    source = work_dir / "source"
    shutil.rmtree(source, ignore_errors=True)
    for rel, content in fixture.files.items():
        target = source / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    try:
        prepared = prepare(adapter, backend, _FixtureFiles(fixture.files), source, work_dir)
    except SandboxError as exc:
        return [Check("environment", False, f"{exc} {exc.log_text[-2000:]}".strip())]
    checks = [Check("environment", True, prepared.summary)]

    def probe(function: str, **fields: Any) -> Result:  # noqa: ANN401 - request fields
        request = ProbeRequest(language=adapter.name, path=fixture.path, function=function)
        return call(prepared, replace(request, **fields))

    cases: list[tuple[str, bool, Callable[[], Check]]] = [
        ("returns a value", False, lambda: _returns(probe)),
        ("raises an error", False, lambda: _raises(probe, fixture.error_type)),
        ("captures printed output", False, lambda: _prints(probe)),
        ("stops at the time limit", False, lambda: _times_out(probe)),
        ("reports a blocked reach-out", False, lambda: _reach(probe)),
        ("stubs a call and records it", False, lambda: _stub(probe, fixture.stub_target)),
        ("a stub can raise", False, lambda: _stub_raises(probe, fixture.stub_target)),
        ("sandbox has no network", True, lambda: _raw_reach(probe)),
        ("sandbox source is read-only", True, lambda: _write(probe)),
    ]
    if adapter.can_trace:
        cases.append(("records a trace", False, lambda: _trace(probe)))
    for name, needs_isolation, run in cases:
        if needs_isolation and not backend.isolated:
            checks.append(Check(name, True, "the backend is not isolated", skipped=True))
            continue
        try:
            check = run()
        except SandboxError as exc:
            check = Check(name, False, f"the sandbox failed: {exc}")
        checks.append(replace(check, name=name))
    return checks


Probe = Callable[..., Result]


def _returns(probe: Probe) -> Check:
    result = probe("add", args=[2, 3])
    ok = result["status"] == "returned" and _value(result) == 5
    return Check("", ok, "" if ok else f"got {result['status']}: {result.get('value')}")


def _raises(probe: Probe, error_type: str) -> Check:
    result = probe("fail")
    kind = _exception_type(result)
    message = (result.get("exception") or {}).get("message")
    ok = result["status"] == "raised" and error_type.endswith(kind.split(".")[-1])
    ok = ok and message == "boom"
    return Check("", ok, "" if ok else f"got {result['status']}: {kind} {message!r}")


def _prints(probe: Probe) -> Check:
    result = probe("shout", args=["hi there"])
    ok = result["status"] == "returned" and "hi there" in result["stdout"] and _value(result) == 8
    return Check("", ok, "" if ok else f"got {result['status']}, stdout {result['stdout']!r}")


def _times_out(probe: Probe) -> Check:
    result = probe("spin", limits=replace(DEFAULT_LIMITS, seconds=3.0))
    ok = result["status"] == "timeout"
    return Check("", ok, "" if ok else f"got {result['status']}")


def _reach(probe: Probe) -> Check:
    result = probe("reach")
    hosts = [b["host"] for b in result["blocked"]]
    ok = result["status"] == "raised" and "example.com" in hosts
    return Check("", ok, "" if ok else f"got {result['status']}, blocked {hosts}")


def _stub(probe: Probe, target: str) -> Check:
    result = probe("notify_twice", stubs=(Stub(target, "return", None),))
    made = [c for c in result["calls"] if c["stub"] == target]
    ok = result["status"] == "returned" and len(made) == 2 and "hello" in made[0]["call"]
    detail = f"got {result['status']} {_exception_type(result)}, calls {result['calls']}"
    return Check("", ok, "" if ok else detail)


def _stub_raises(probe: Probe, target: str) -> Check:
    stub = Stub(target, "raise", {"type": "TimeoutError", "message": "slow"})
    result = probe("notify_twice", stubs=(stub,))
    ok = result["status"] == "raised" and _exception_type(result).endswith("TimeoutError")
    return Check("", ok, "" if ok else f"got {result['status']} {_exception_type(result)}")


def _raw_reach(probe: Probe) -> Check:
    result = probe("raw_reach")
    ok = result["status"] in ("raised", "timeout")
    return Check("", ok, "" if ok else "the call reached the network")


def _write(probe: Probe) -> Check:
    result = probe("write_file")
    ok = result["status"] == "raised"
    return Check("", ok, "" if ok else "the call wrote into the source folder")


def _trace(probe: Probe) -> Check:
    result = probe("loop", args=[3], trace=True)
    steps = (result.get("trace") or {}).get("steps", [])
    kinds = [s["kind"] for s in steps]
    returned = [s for s in steps if s["kind"] == "return" and s["function"] == "loop"]
    ok = (
        result["status"] == "returned"
        and kinds[:1] == ["call"]
        and "line" in kinds
        and bool(returned)
        and returned[-1].get("value") == "3"
    )
    return Check("", ok, "" if ok else f"got {result['status']}, steps {kinds[:12]}")


def summarise(checks: list[Check]) -> tuple[bool, str]:
    failed = [c for c in checks if not c.ok]
    passed = sum(1 for c in checks if c.ok and not c.skipped)
    skipped = sum(1 for c in checks if c.skipped)
    text = f"{passed} passed, {len(failed)} failed, {skipped} skipped"
    return not failed, text


__all__ = ["Check", "Prepared", "run_conformance", "summarise"]
