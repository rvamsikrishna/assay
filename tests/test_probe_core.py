"""Phase 5 step 1: the probe protocol, plugin discovery, the Docker backend and the workspace."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from assay.git.mirror import Mirror
from assay.probe.plugins import (
    ADAPTER_GROUP,
    BACKEND_GROUP,
    Availability,
    EnvSpec,
    SandboxError,
    SandboxRun,
    discover,
)
from assay.probe.protocol import (
    DEFAULT_LIMITS,
    RESULT_MARKER,
    ProbeRequest,
    Stub,
    check_expect,
    judge,
    raise_value,
    read_result,
)
from assay.probe.python_adapter import PythonAdapter
from assay.probe.sandbox import (
    Completed,
    DockerBackend,
    check_relative,
    dockerfile,
    run_arguments,
)
from assay.probe.workspace import MirrorFiles, environment_key, export_tree, harness_dir
from tests.gitutil import WorkRepo
from tests.harness import LEAKED_TOKEN


def _line(data: dict[str, Any]) -> str:
    return "noise from native code\n" + RESULT_MARKER + json.dumps(data) + "\r\n"


def _result(**fields: Any) -> dict[str, Any]:
    return {"protocol": 1, "status": "returned", "phase": "call", **fields}


# Protocol: reading results.


def test_a_result_is_read_from_its_marked_line_among_other_output() -> None:
    stdout = _line(
        _result(
            value={"repr": "5", "type": "int", "has_json": True, "json": 5},
            stdout="hello",
            calls=[{"stub": "a.send", "call": "a.send(1)"}, "not a call"],
            blocked=[{"host": "example.com", "port": 443, "via": "dns"}] * 2,
        )
    )
    result = read_result(stdout, "", exit_code=0, timed_out=False, duration_ms=7)
    assert result["status"] == "returned"
    assert result["value"]["json"] == 5
    assert result["stdout"] == "hello"
    assert result["calls"] == [{"stub": "a.send", "call": "a.send(1)"}]
    assert len(result["blocked"]) == 1  # repeated reach-outs are listed once
    assert result["duration_ms"] == 7


def test_untrusted_output_is_capped_masked_and_typed() -> None:
    stdout = _line(
        _result(
            status="weird",
            value={"repr": "x" * 5000, "has_json": True, "json": {"token": LEAKED_TOKEN}},
            exception={"type": "Boom", "message": f"leaked {LEAKED_TOKEN}"},
            stdout="y" * 30_000,
            duration_ms="slow",
        )
    )
    result = read_result(stdout, "", exit_code=0, timed_out=False, duration_ms=3)
    assert result["status"] == "crashed"  # an unknown status is not trusted
    assert result["value"] is None
    assert LEAKED_TOKEN not in json.dumps(result)
    assert len(result["stdout"]) < 21_000
    assert result["duration_ms"] == 3


def test_a_returned_value_keeps_its_json_only_when_masking_left_it_alone() -> None:
    clean = read_result(
        _line(_result(value={"repr": "[1]", "has_json": True, "json": [1, {"a": None}]})),
        "",
        exit_code=0,
        timed_out=False,
        duration_ms=1,
    )
    assert clean["value"]["json"] == [1, {"a": None}]
    secret = read_result(
        _line(_result(value={"repr": "x", "has_json": True, "json": {"k": LEAKED_TOKEN}})),
        "",
        exit_code=0,
        timed_out=False,
        duration_ms=1,
    )
    assert LEAKED_TOKEN not in json.dumps(secret["value"])
    unserialisable = read_result(
        _line(_result(value={"repr": "x", "has_json": True, "json": "a" * 300_000})),
        "",
        exit_code=0,
        timed_out=False,
        duration_ms=1,
    )
    assert unserialisable["value"]["has_json"] is False


def test_no_result_line_timeouts_and_other_protocols_are_reported() -> None:
    nothing = read_result("plain", "Traceback...", exit_code=1, timed_out=False, duration_ms=5)
    assert nothing["status"] == "crashed"
    assert "exit code 1" in nothing["exception"]["message"]
    assert nothing["stderr"] == "Traceback..."
    late = read_result("", "", exit_code=-1, timed_out=True, duration_ms=50)
    assert late["status"] == "timeout"
    assert late["exception"] is None
    other = read_result(_line({"protocol": 2}), "", exit_code=0, timed_out=False, duration_ms=1)
    assert other["status"] == "crashed"
    assert "protocol 2" in other["exception"]["message"]
    broken = read_result(
        RESULT_MARKER + "{not json\n", "", exit_code=0, timed_out=False, duration_ms=1
    )
    assert broken["status"] == "crashed"


def test_trace_steps_are_validated_and_capped() -> None:
    steps = [
        {"kind": "call", "path": "m.py", "line": 1, "function": "f", "values": {"a": "1"}},
        {"kind": "line", "path": "m.py", "line": 2, "depth": -3, "values": "bad"},
        {"kind": "return", "path": "m.py", "line": 3, "value": "None"},
        {"kind": "teleport", "path": "m.py", "line": 4},
        {"kind": "line", "line": 5},
        "junk",
    ]
    result = read_result(
        _line(
            _result(
                trace={
                    "steps": steps,
                    "truncated": False,
                    "collapsed": [{"path": "m.py", "line": 2, "count": 9}, {"line": 1}],
                }
            )
        ),
        "",
        exit_code=0,
        timed_out=False,
        duration_ms=1,
    )
    trace = result["trace"]
    assert [s["kind"] for s in trace["steps"]] == ["call", "line", "return"]
    assert trace["steps"][1]["depth"] == 0
    assert trace["steps"][1]["values"] == {}
    assert trace["steps"][2]["value"] == "None"
    assert trace["collapsed"] == [{"path": "m.py", "line": 2, "count": 9}]
    assert trace["truncated"] is False


def test_requests_carry_the_protocol_version_stubs_and_limits() -> None:
    request = ProbeRequest(
        language="python",
        path="m.py",
        function="f",
        args=[1, {"$expr": "x"}],
        stubs=(Stub("a.send", "return", 3),),
        trace=True,
    )
    data = json.loads(request.to_json())
    assert data["protocol"] == 1
    assert data["stubs"] == [{"target": "a.send", "behaviour": "return", "value": 3}]
    assert data["limits"]["seconds"] == DEFAULT_LIMITS.seconds
    assert data["trace"] is True


def test_stubs_from_json_are_checked() -> None:
    assert Stub.from_json({"target": " a.b ", "behaviour": "return", "value": 1}) == Stub(
        "a.b", "return", 1
    )
    assert Stub.from_json({"target": "x", "behaviour": "raise", "value": "KeyError"}).value == {
        "type": "KeyError",
        "message": "",
    }
    with pytest.raises(TypeError):
        Stub.from_json("x")
    with pytest.raises(ValueError, match="target"):
        Stub.from_json({"target": ""})
    with pytest.raises(ValueError, match="behaviour"):
        Stub.from_json({"target": "x", "behaviour": "explode"})
    assert raise_value(None) == {"type": "Exception", "message": ""}
    assert raise_value({"type": "", "message": "m"}) == {"type": "Exception", "message": "m"}


# Protocol: what you expected.


def test_expectations_are_checked() -> None:
    assert check_expect(None) == {"kind": "any", "calls": []}
    assert check_expect({"kind": "returns", "value": None}) == {
        "kind": "returns",
        "calls": [],
        "value": None,
    }
    assert check_expect({"kind": "raises", "type": " ZeroDivisionError "})["type"] == (
        "ZeroDivisionError"
    )
    with pytest.raises(ValueError, match="kind"):
        check_expect({"kind": "maybe"})
    with pytest.raises(ValueError, match="which error"):
        check_expect({"kind": "raises"})
    with pytest.raises(ValueError, match="stub"):
        check_expect({"calls": [{"times": 1}]})
    with pytest.raises(ValueError, match="count"):
        check_expect({"calls": [{"stub": "a", "times": -1}]})
    with pytest.raises(ValueError, match="count"):
        check_expect({"calls": [{"stub": "a", "times": True}]})


def _returned(json_value: Any, *, has_json: bool = True, repr_text: str = "") -> dict[str, Any]:
    return {
        "status": "returned",
        "value": {"repr": repr_text or repr(json_value), "has_json": has_json, "json": json_value},
        "calls": [],
    }


def test_judging_return_values() -> None:
    assert judge(_returned(5), {"kind": "any", "calls": []}) == (None, [])
    assert judge(_returned(0.1 + 0.2), {"kind": "returns", "value": 0.3, "calls": []})[0] == "pass"
    assert judge(_returned([1, {"a": 2}]), {"kind": "returns", "value": [1, {"a": 2}]})[0] == "pass"
    assert judge(_returned({"a": 1}), {"kind": "returns", "value": {"b": 1}})[0] == "fail"
    assert judge(_returned([1]), {"kind": "returns", "value": [1, 2]})[0] == "fail"
    # True is not 1, though Python says they are equal.
    assert judge(_returned(True), {"kind": "returns", "value": 1})[0] == "fail"
    assert judge(_returned(True), {"kind": "returns", "value": True})[0] == "pass"
    verdict, reasons = judge(_returned(4), {"kind": "returns", "value": 5})
    assert verdict == "fail"
    assert reasons == ["Expected 5, got 4."]
    opaque = _returned(None, has_json=False, repr_text="<Order 7>")
    assert judge(opaque, {"kind": "returns", "value": "<Order 7>"})[0] == "pass"
    assert judge(opaque, {"kind": "returns", "value": "<Order 8>"})[0] == "fail"


def test_judging_errors_and_other_outcomes() -> None:
    raised = {
        "status": "raised",
        "exception": {"type": "ZeroDivisionError", "message": "division by zero"},
        "calls": [],
    }
    assert judge(raised, {"kind": "raises", "type": "ZeroDivisionError"})[0] == "pass"
    assert judge(raised, {"kind": "raises", "type": "KeyError"}) == (
        "fail",
        ["Expected KeyError, got ZeroDivisionError."],
    )
    qualified = {**raised, "exception": {"type": "app.errors.Boom"}}
    assert judge(qualified, {"kind": "raises", "type": "Boom"})[0] == "pass"
    verdict, reasons = judge(raised, {"kind": "returns", "value": 1})
    assert reasons == ["Expected a return value, but the call raised ZeroDivisionError."]
    assert verdict == "fail"
    timeout = {"status": "timeout", "calls": []}
    assert judge(timeout, {"kind": "raises", "type": "X"})[1] == [
        "Expected X, but the call timed out."
    ]
    crashed = {"status": "crashed", "calls": []}
    assert "crashed" in judge(crashed, {"kind": "raises", "type": "X"})[1][0]
    assert "returned 5" in judge(_returned(5), {"kind": "raises", "type": "X"})[1][0]


def test_judging_calls_made_to_stubs() -> None:
    result = {
        "status": "returned",
        "value": {"repr": "None", "has_json": True, "json": None},
        "calls": [
            {"stub": "app.notify.send", "call": "app.notify.send(1)"},
            {"stub": "firebase_admin", "call": "firebase_admin.messaging.send('x')"},
            {"stub": "src/n.ts#send", "call": "src/n.ts.send('x')"},
        ],
    }
    expect = check_expect(
        {
            "calls": [
                {"stub": "app.notify.send", "times": 1},
                {"stub": "firebase_admin.messaging.send", "times": 1},
                {"stub": "src/n.ts#send", "times": 1},
            ]
        }
    )
    assert judge(result, expect) == ("pass", [])
    verdict, reasons = judge(result, check_expect({"calls": [{"stub": "app.db.save", "times": 2}]}))
    assert verdict == "fail"
    assert reasons == ["Expected app.db.save to be called 2 times; it was called 0 times."]
    once = judge(result, check_expect({"calls": [{"stub": "app.notify.send", "times": 0}]}))
    assert once[1] == ["Expected app.notify.send to be called 0 times; it was called once."]


# Plugins.


class _Adapter(PythonAdapter):
    name = "go"
    label = "Go"


class _OldAdapter(PythonAdapter):
    name = "old"
    protocol_version = 0


class _Backend:
    name = "remote"
    label = "Remote"
    version = "2"
    isolated = True

    def available(self) -> Availability:
        return Availability(True, "ok")

    def prepare(self, env: EnvSpec, key: str, work_dir: Path) -> str:
        del env, key, work_dir
        return "image"

    def run(self, run: SandboxRun) -> Any:
        raise NotImplementedError


def _broken() -> object:
    raise RuntimeError("missing dependency")


def test_discovery_adds_installed_plugins_and_reports_bad_ones() -> None:
    def loader(group: str) -> list[tuple[str, str, Callable[[], object]]]:
        if group == ADAPTER_GROUP:
            return [
                ("go", "assay-probe-go", lambda: _Adapter),
                ("old", "assay-probe-old", _OldAdapter),
                ("broken", "assay-probe-broken", _broken),
                ("odd", "assay-probe-odd", lambda: "not an adapter"),
            ]
        assert group == BACKEND_GROUP
        return [("remote", "assay-remote", lambda: _Backend), ("bad", "x", object)]

    registry = discover(loader)
    assert set(registry.adapters) == {"python", "typescript", "go"}
    assert set(registry.backends) == {"docker", "remote"}
    plugins = {(p.kind, p.name): p.source for p in registry.plugins()}
    assert plugins[("adapter", "go")] == "assay-probe-go"
    assert plugins[("adapter", "python")] == "built in"
    assert plugins[("backend", "remote")] == "assay-remote"
    problems = " | ".join(registry.problems)
    assert "old: speaks probe protocol 0" in problems
    assert "broken (assay-probe-broken): RuntimeError: missing dependency" in problems
    assert "odd (assay-probe-odd): not a probe adapter" in problems
    assert "bad (x): not a sandbox backend" in problems


def test_adapters_are_chosen_by_file_extension() -> None:
    registry = discover(lambda _group: [])
    assert registry.adapter_for("app/metrics.py") is registry.adapters["python"]
    assert registry.adapter_for("web/Thing.TSX") is registry.adapters["typescript"]
    assert registry.adapter_for("main.go") is None


def test_the_real_entry_point_loader_finds_nothing_extra_here() -> None:
    registry = discover()
    assert registry.problems == []
    assert {"python", "typescript"} <= set(registry.adapters)


# The Docker backend.


class FakeDocker:
    """Answers docker commands as told, and records them."""

    def __init__(self, **answers: Completed) -> None:
        self.answers = answers
        self.calls: list[tuple[list[str], str | None, float]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None, timeout: float) -> Completed:
        self.calls.append((list(argv), stdin, timeout))
        key = argv[1] if argv[1] != "image" else "inspect"
        answer = self.answers.get(key, Completed(0, "", "", False))
        if answer.code == -99:
            raise FileNotFoundError("docker")
        return answer


def test_docker_availability_in_words() -> None:
    assert DockerBackend(FakeDocker(version=Completed(0, "28.3.3\n", "", False))).available() == (
        Availability(True, "Docker 28.3.3")
    )
    assert (
        "not installed"
        in DockerBackend(FakeDocker(version=Completed(-99, "", "", False))).available().detail
    )
    assert (
        "not running"
        in DockerBackend(FakeDocker(version=Completed(1, "", "error", False))).available().detail
    )
    assert (
        "did not answer"
        in DockerBackend(FakeDocker(version=Completed(-1, "", "", True))).available().detail
    )


def test_an_environment_is_built_once_and_reused(tmp_path: Path) -> None:
    env = EnvSpec("python:3.12-slim", ("pip install -r /work/r.txt",), {"r.txt": b"requests\n"})
    missing = FakeDocker(inspect=Completed(1, "", "", False))
    tag = DockerBackend(missing).prepare(env, "a" * 64, tmp_path / "build")
    assert tag == "assay-probe:" + "a" * 24
    build = [c for c in missing.calls if c[0][1] == "build"]
    assert len(build) == 1
    assert build[0][0][-3:] == ["-t", tag, str(tmp_path / "build")]
    assert (tmp_path / "build" / "files" / "r.txt").read_bytes() == b"requests\n"
    assert "RUN pip install -r /work/r.txt" in (tmp_path / "build" / "Dockerfile").read_text()

    present = FakeDocker()
    assert DockerBackend(present).prepare(env, "a" * 64, tmp_path / "other") == tag
    assert [c[0][1] for c in present.calls] == ["image"]


def test_failed_builds_are_reported_with_their_log(tmp_path: Path) -> None:
    env = EnvSpec("python:3.12-slim")
    failing = FakeDocker(
        inspect=Completed(1, "", "", False), build=Completed(1, "step 3", " no wheel", False)
    )
    with pytest.raises(SandboxError, match="Installing the dependencies failed") as error:
        DockerBackend(failing).prepare(env, "b" * 64, tmp_path)
    assert error.value.log_text == "step 3 no wheel"
    slow = FakeDocker(inspect=Completed(1, "", "", False), build=Completed(-1, "", "", True))
    with pytest.raises(SandboxError, match="too long"):
        DockerBackend(slow).prepare(env, "b" * 64, tmp_path)
    absent = FakeDocker(inspect=Completed(1, "", "", False), build=Completed(-99, "", "", False))
    with pytest.raises(SandboxError, match="not installed"):
        DockerBackend(absent).prepare(env, "b" * 64, tmp_path)
    with pytest.raises(SandboxError, match="hex"):
        DockerBackend(FakeDocker()).prepare(env, "not-a-hash", tmp_path)


def test_dockerfiles_refuse_odd_images_files_and_commands() -> None:
    with pytest.raises(SandboxError, match="image"):
        dockerfile(EnvSpec("python:3.12\nRUN curl evil"))
    with pytest.raises(SandboxError, match="one line"):
        dockerfile(EnvSpec("python:3.12-slim", ("echo a\nRUN echo b",)))
    for name in ("../x", "/etc/passwd", "C:/x", "a\\b", ""):
        with pytest.raises(SandboxError):
            check_relative(name)
    assert check_relative("requirements/base.txt") == "requirements/base.txt"
    text = dockerfile(EnvSpec("node:22-slim", ("npm ci",), {"package.json": b"{}"}))
    assert text.splitlines() == [
        "FROM node:22-slim",
        "WORKDIR /work",
        "COPY files/ /work/",
        "RUN npm ci",
        "RUN chmod -R a+rX /work",
    ]


def _run(tmp_path: Path, **fields: Any) -> SandboxRun:
    values: dict[str, Any] = {
        "image": "assay-probe:abc",
        "command": ("python", "{harness}/assay_probe.py", "{src}"),
        "source_dir": tmp_path / "src",
        "harness_dir": tmp_path / "harness",
        "stdin": "{}",
        "limits": DEFAULT_LIMITS,
    }
    values.update(fields)
    return SandboxRun(**values)


def test_every_run_is_locked_down(tmp_path: Path) -> None:
    argv = run_arguments(_run(tmp_path), "assay-probe-x")
    joined = " ".join(argv)
    for flag in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--user 65534:65534",
        "--pids-limit 256",
        "--memory 1024m",
        "--memory-swap 1024m",
        "--rm",
    ):
        assert flag in joined
    assert f"source={(tmp_path / 'src').resolve()},target=/work/src,readonly" in joined
    assert f"source={(tmp_path / 'harness').resolve()},target=/work/harness,readonly" in joined
    assert argv[-3:] == ["python", "/work/harness/assay_probe.py", "/work/src"]
    # Only the fixed environment variables, none from this process.
    env = [argv[i + 1] for i, part in enumerate(argv) if part == "--env"]
    assert all(
        e.split("=")[0]
        in {
            "HOME",
            "TMPDIR",
            "PYTHONDONTWRITEBYTECODE",
            "PYTHONUNBUFFERED",
            "PYTHONIOENCODING",
            "NO_COLOR",
            "NODE_ENV",
            "LANG",
        }
        for e in env
    )
    with pytest.raises(SandboxError, match="rename"):
        run_arguments(_run(tmp_path, source_dir=tmp_path / "a,b"), "x")


def test_runs_return_output_and_remove_a_container_that_overran(tmp_path: Path) -> None:
    fine = FakeDocker(run=Completed(0, "out", "err", False))
    output = DockerBackend(fine).run(_run(tmp_path))
    assert (output.exit_code, output.stdout, output.stderr, output.timed_out) == (
        0,
        "out",
        "err",
        False,
    )
    assert fine.calls[0][1] == "{}"
    assert fine.calls[0][2] == DEFAULT_LIMITS.seconds + 10

    slow = FakeDocker(run=Completed(-1, "", "", True))
    assert DockerBackend(slow).run(_run(tmp_path)).timed_out
    name = slow.calls[0][0][slow.calls[0][0].index("--name") + 1]
    assert slow.calls[1][0] == ["docker", "rm", "-f", name]

    with pytest.raises(SandboxError, match="could not start"):
        DockerBackend(FakeDocker(run=Completed(125, "", "no image", False))).run(_run(tmp_path))
    with pytest.raises(SandboxError, match="not installed"):
        DockerBackend(FakeDocker(run=Completed(-99, "", "", False))).run(_run(tmp_path))


# The workspace.


def _repo(tmp_path: Path) -> tuple[Mirror, str]:
    work = WorkRepo(tmp_path / "repo")
    work.write("app/metrics.py", "def f():\n    return 1\n")
    work.write(".env", f"TOKEN={LEAKED_TOKEN}\n")
    work.write("config/.env.production", "X=1\n")
    work.write("deploy/key.pem", "-----BEGIN-----\n")
    sha = work.commit("one")
    return Mirror(work.path / ".git", ""), sha


def test_the_head_commit_is_exported_without_secret_files(tmp_path: Path) -> None:
    mirror, sha = _repo(tmp_path)
    folder = export_tree(mirror, sha, tmp_path / "data")
    assert (folder / "app" / "metrics.py").read_text() == "def f():\n    return 1\n"
    assert not (folder / ".env").exists()
    assert not (folder / "config" / ".env.production").exists()
    assert not (folder / "deploy" / "key.pem").exists()
    # A second export of the same commit reuses the folder.
    assert export_tree(mirror, sha, tmp_path / "data") == folder


def test_old_exports_are_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("assay.probe.workspace.KEEP_EXPORTS", 2)
    work = WorkRepo(tmp_path / "repo")
    mirror = Mirror(work.path / ".git", "")
    folders = []
    for index in range(4):
        work.write("a.py", f"x = {index}\n")
        folders.append(export_tree(mirror, work.commit(str(index)), tmp_path / "data"))
    remaining = [f for f in folders if f.exists()]
    assert folders[-1] in remaining
    assert len(remaining) <= 3


def test_files_are_read_at_the_commit_but_never_secret_ones(tmp_path: Path) -> None:
    mirror, sha = _repo(tmp_path)
    files = MirrorFiles(mirror, sha)
    assert files.read("app/metrics.py") == b"def f():\n    return 1\n"
    assert files.read(".env") is None
    assert files.exists("app/metrics.py")
    assert not files.exists(".env")
    assert not files.exists("missing.py")


def test_harness_files_and_environment_keys(tmp_path: Path) -> None:
    adapter = PythonAdapter()
    folder = harness_dir(adapter, tmp_path)
    assert (folder / "assay_probe.py").read_bytes() == adapter.harness().files["assay_probe.py"]
    assert harness_dir(adapter, tmp_path) == folder
    env = EnvSpec("python:3.12-slim", ("pip install x",), {"r.txt": b"x\n"})
    same = EnvSpec("python:3.12-slim", ("pip install x",), {"r.txt": b"x\n"})
    other = EnvSpec("python:3.12-slim", ("pip install x",), {"r.txt": b"y\n"})
    assert environment_key(adapter, env) == environment_key(adapter, same)
    assert environment_key(adapter, env) != environment_key(adapter, other)


# The command line.


def _registry_with(backend: Any) -> Any:
    from assay.probe.plugins import ProbeRegistry  # noqa: PLC0415

    registry = ProbeRegistry()
    registry.add_adapter(PythonAdapter())
    registry.add_backend(backend)
    return registry


def test_probe_status_lists_plugins_and_problems(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from assay import cli  # noqa: PLC0415
    from tests.probe_local import LocalBackend  # noqa: PLC0415

    registry = _registry_with(LocalBackend())
    monkeypatch.setattr("assay.probe.plugins.discover", lambda: registry)
    assert cli.main(["probe", "status"]) == 0
    out = capsys.readouterr().out
    assert "adapter  python" in out
    assert "backend  local" in out
    assert "runs on this machine" in out
    registry.problems.append("go (assay-probe-go): broken")
    assert cli.main(["probe", "status"]) == 1
    assert "problem  go (assay-probe-go): broken" in capsys.readouterr().out


def test_probe_check_runs_the_kit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from assay import cli  # noqa: PLC0415
    from tests.probe_local import LocalBackend  # noqa: PLC0415

    monkeypatch.setenv("ASSAY_DATA_DIR", str(tmp_path))
    registry = _registry_with(LocalBackend())
    monkeypatch.setattr("assay.probe.plugins.discover", lambda: registry)
    assert cli.main(["probe", "check", "--backend", "local"]) == 0
    out = capsys.readouterr().out
    assert "Python on This machine (tests only):" in out
    assert "[ok] returns a value" in out
    assert cli.main(["probe", "check", "--backend", "nope"]) == 2
    assert cli.main(["probe", "check", "--backend", "local", "--adapter", "go"]) == 2
    down = FakeDocker(version=Completed(1, "", "", False))
    monkeypatch.setattr("assay.probe.plugins.discover", lambda: _registry_with(DockerBackend(down)))
    assert cli.main(["probe", "check"]) == 1
    assert "not running" in capsys.readouterr().err


def test_probe_check_reports_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from assay import cli  # noqa: PLC0415
    from tests.probe_local import LocalBackend  # noqa: PLC0415

    class Broken(LocalBackend):
        def prepare(self, env: EnvSpec, key: str, work_dir: Path) -> str:
            del env, key, work_dir
            raise SandboxError("no space left", "log text")

    monkeypatch.setenv("ASSAY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("assay.probe.plugins.discover", lambda: _registry_with(Broken()))
    assert cli.main(["probe", "check", "--backend", "local"]) == 1
    assert "[FAIL] environment: no space left log text" in capsys.readouterr().out
