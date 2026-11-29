"""Phase 5 step 2: the Python adapter and its harness, run on this machine."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from assay.probe.conformance import run_conformance, summarise
from assay.probe.protocol import ProbeRequest, Stub
from assay.probe.python_adapter import (
    PythonAdapter,
    find_functions,
    python_version,
    requirement_lines,
    requirements,
)
from assay.probe.runner import Prepared, call
from assay.probe.workspace import harness_dir
from tests.probe_local import LocalBackend


class Files:
    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    def read(self, path: str) -> bytes | None:
        text = self.files.get(path)
        return text.encode() if text is not None else None

    def exists(self, path: str) -> bool:
        return path in self.files


SOURCE = '''import functools


def plain(a, b=2):
    """Adds."""
    return a + b


@functools.lru_cache
def cached(
    x,
    y,
):
    return x


async def later(x):
    return x * 2


class Orders:
    def __init__(self, scale=1):
        self.scale = scale

    def total(self, rows):
        def helper(r):
            return r * self.scale
        return sum(helper(r) for r in rows)

    @staticmethod
    def zero():
        return 0
'''


def test_functions_are_found_with_their_lines_and_signatures() -> None:
    found = {f.qualname: f for f in find_functions("app/m.py", SOURCE)}
    assert list(found) == [
        "plain",
        "cached",
        "later",
        "Orders.__init__",
        "Orders.total",
        "Orders.total.helper",
        "Orders.zero",
    ]
    assert found["plain"].line == 4
    assert found["plain"].end_line == 6
    assert found["plain"].signature == "def plain(a, b=2):"
    assert found["plain"].doc == "Adds."
    # The decorator line starts the function; the signature spans its lines.
    assert found["cached"].line == 9
    assert found["cached"].signature == "def cached( x, y, ):"
    assert found["later"].signature == "async def later(x):"
    assert found["Orders.total.helper"].blocked == "a nested function"
    assert found["Orders.total"].blocked == ""
    assert found["Orders.total"].name == "total"
    assert find_functions("x.py", "def broken(:\n") == []


def test_the_python_version_comes_from_the_repository() -> None:
    assert python_version(Files({})) == "3.12"
    assert python_version(Files({".python-version": "3.11.4\n"})) == "3.11"
    assert python_version(Files({".python-version": "pypy3.9"})) == "3.12"
    assert python_version(Files({"pyproject.toml": '[project]\nrequires-python = ">=3.13"\n'})) == (
        "3.13"
    )
    assert python_version(Files({"pyproject.toml": '[project]\nrequires-python = ">=3.9"\n'})) == (
        "3.12"
    )
    assert python_version(Files({"pyproject.toml": "not toml ["})) == "3.12"


def test_requirements_leave_out_what_cannot_install_from_manifests_alone() -> None:
    text = (
        "# comment\nrequests==2.32.0  # pinned\n-e .\n-r dev.txt\n./local\n"
        "--no-binary :all:\nlib @ file:///x\nflask\n"
    )
    assert requirement_lines(text) == ["requests==2.32.0", "flask"]


def test_requirements_cannot_choose_where_packages_come_from() -> None:
    # The install has network access while the image is built: only names from the public index.
    text = (
        "--index-url https://evil.test/simple\n"
        "--extra-index-url https://evil.test/simple\n"
        "-i https://evil.test/simple\n"
        "--trusted-host evil.test\n"
        "git+https://evil.test/pkg.git\n"
        "pkg @ https://evil.test/pkg-1.0.tar.gz\n"
        "https://evil.test/other.whl\n"
        "Hg+ssh://evil.test/x\n"
        "urllib3>=2; python_version >= '3.8'\n"
    )
    assert requirement_lines(text) == ["urllib3>=2; python_version >= '3.8'"]


def test_requirements_come_from_requirements_and_pyproject() -> None:
    lines, sources = requirements(
        Files(
            {
                "requirements.txt": "requests\nflask\n",
                "pyproject.toml": '[project]\ndependencies = ["flask", "pydantic>=2"]\n',
            }
        )
    )
    assert lines == ["requests", "flask", "pydantic>=2"]
    assert sources == ["requirements.txt", "pyproject.toml"]
    poetry = requirements(
        Files(
            {
                "pyproject.toml": "[tool.poetry.dependencies]\n"
                'python = "^3.11"\nfirebase-admin = "^6"\n'
            }
        )
    )
    assert poetry == (["firebase-admin"], ["pyproject.toml (Poetry)"])


def test_the_environment_installs_what_the_repository_names() -> None:
    adapter = PythonAdapter()
    env = adapter.environment(Files({"requirements.txt": "requests\n"}))
    assert env.base_image == "python:3.12-slim"
    assert env.files == {"assay-requirements.txt": b"requests\n"}
    assert "pip install" in env.install[0]
    # Built wheels only: a source package would run its own setup code with network access.
    assert "--only-binary=:all:" in env.install[0]
    assert env.summary == "Python 3.12, 1 package from requirements.txt (built wheels only)"
    bare = adapter.environment(Files({".python-version": "3.11"}))
    assert bare.install == ()
    assert bare.summary == "Python 3.11, no dependencies found"
    assert adapter.detects(Files({"setup.cfg": ""}))
    assert not adapter.detects(Files({"package.json": "{}"}))


# The harness, run on this machine.


def _prepared(tmp_path: Path, files: dict[str, str]) -> Prepared:
    source = tmp_path / "src"
    for rel, text in files.items():
        target = source / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    adapter = PythonAdapter()
    return Prepared(
        adapter=adapter,
        backend=LocalBackend(),
        image="local",
        source_dir=source,
        harness_dir=harness_dir(adapter, tmp_path / "data"),
        summary="",
    )


def _probe(prepared: Prepared, path: str, function: str, **fields: Any) -> dict[str, Any]:
    return dict(
        call(prepared, ProbeRequest(language="python", path=path, function=function, **fields))
    )


def test_the_conformance_kit_passes_for_python(tmp_path: Path) -> None:
    checks = run_conformance(PythonAdapter(), LocalBackend(), tmp_path)
    ok, words = summarise(checks)
    assert ok, "\n".join(str(c) for c in checks)
    assert words.endswith("2 skipped")


METRICS = """from app import notify


def metric_0_1(rows):
    return sum(r[1] for r in rows) / len(rows)


def alert(user_id, amount):
    if amount <= 0:
        return None
    message = notify.send_notification(user_id, f"Paid {amount}")
    return message["id"]


def alert_twice(user_id):
    return [alert(user_id, 1), alert(user_id, 2)]


def gen(n):
    for i in range(n):
        yield i


def total(n):
    t = 0
    for i in range(n):
        t += i
    return t


def when(day):
    return day.isoformat()
"""

NOTIFY = """import firebase_admin
from firebase_admin import messaging


def send_notification(user_id, title):
    return messaging.send(messaging.Message(token=str(user_id), title=title))
"""


def test_an_empty_list_divides_by_zero(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path, {"app/__init__.py": "", "app/metrics.py": METRICS, "app/notify.py": NOTIFY}
    )
    stubs = (Stub("firebase_admin"),)
    result = _probe(prepared, "app/metrics.py", "metric_0_1", args=[[]], stubs=stubs)
    assert result["status"] == "raised"
    assert result["exception"]["type"] == "ZeroDivisionError"
    assert result["exception"]["where"] == {"path": "app/metrics.py", "line": 5}
    fine = _probe(prepared, "app/metrics.py", "metric_0_1", args=[[[0, 2], [0, 4]]], stubs=stubs)
    assert fine["value"]["json"] == 3.0


def test_a_package_that_is_not_installed_is_faked_and_its_calls_recorded(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path, {"app/__init__.py": "", "app/metrics.py": METRICS, "app/notify.py": NOTIFY}
    )
    result = _probe(
        prepared,
        "app/metrics.py",
        "alert",
        args=[42, 10],
        stubs=(Stub("firebase_admin.messaging.send", "return", "msg-1"),),
    )
    # A Mock is not subscriptable: the fake returned by Message() leaks into "id" lookups only
    # when send is not configured; here send returns a string, so ["id"] fails on purpose.
    assert result["status"] == "raised"
    assert result["exception"]["type"] == "TypeError"
    calls = [c["call"] for c in result["calls"]]
    assert "firebase_admin.messaging.send(<MagicMock" in calls[0] or any(
        c.startswith("firebase_admin.messaging.send(") for c in calls
    )
    assert any(c.startswith("firebase_admin.messaging.Message(") for c in calls)


def test_a_stub_where_the_name_is_used_returns_a_value(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path, {"app/__init__.py": "", "app/metrics.py": METRICS, "app/notify.py": NOTIFY}
    )
    result = _probe(
        prepared,
        "app/metrics.py",
        "alert",
        args=[42],
        kwargs={"amount": 10},
        stubs=(
            Stub("firebase_admin"),
            Stub("app.metrics.notify.send_notification", "return", {"id": "msg-1"}),
        ),
    )
    assert result["status"] == "returned", result
    assert result["value"]["json"] == "msg-1"
    assert result["calls"] == [
        {
            "stub": "app.metrics.notify.send_notification",
            "call": "app.metrics.notify.send_notification(42, 'Paid 10')",
        }
    ]


def test_a_bare_name_patches_the_module_and_unknown_names_fail(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path, {"app/__init__.py": "", "app/metrics.py": METRICS, "app/notify.py": NOTIFY}
    )
    raised = _probe(
        prepared,
        "app/metrics.py",
        "alert_twice",
        args=[7],
        stubs=(Stub("firebase_admin"), Stub("alert", "raise", {"type": "TimeoutError"})),
    )
    assert raised["status"] == "raised"
    assert raised["exception"]["type"] == "TimeoutError"
    assert raised["calls"] == [{"stub": "alert", "call": "alert(7, 1)"}]
    unknown = _probe(
        prepared, "app/metrics.py", "alert", args=[1, 5], stubs=(Stub("nothing_here", "return", 1),)
    )
    assert unknown["status"] == "crashed"
    assert unknown["phase"] == "load"


def test_import_time_reach_outs_are_reported(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path,
        {
            "svc.py": "import urllib.request\n"
            "TOKEN = urllib.request.urlopen('https://auth.example.com/token')\n"
            "def f():\n    return 1\n"
        },
    )
    result = _probe(prepared, "svc.py", "f")
    assert result["status"] == "crashed"
    assert result["phase"] == "load"
    assert result["blocked"][0]["host"] == "auth.example.com"
    assert result["blocked"][0]["where"] == {"path": "svc.py", "line": 2}


def test_expressions_methods_async_and_generators(tmp_path: Path) -> None:
    prepared = _prepared(tmp_path, {"m.py": SOURCE + "\n" + METRICS.split("\n", 2)[2]})
    date = _probe(
        prepared, "m.py", "when", args=[{"$expr": "__import__('datetime').date(2024, 1, 2)"}]
    )
    assert date["value"]["json"] == "2024-01-02"
    method = _probe(
        prepared, "m.py", "Orders.total", args=[[1, 2]], receiver={"$expr": "Orders(10)"}
    )
    assert method["value"]["json"] == 30
    default = _probe(prepared, "m.py", "Orders.total", args=[[1, 2]])
    assert default["value"]["json"] == 3
    static = _probe(prepared, "m.py", "Orders.zero")
    assert static["value"]["json"] == 0
    awaited = _probe(prepared, "m.py", "later", args=[4])
    assert awaited["value"]["json"] == 8
    listed = _probe(prepared, "m.py", "gen", args=[3])
    assert listed["value"]["json"] == [0, 1, 2]
    missing = _probe(prepared, "m.py", "nope")
    assert missing["status"] == "crashed"
    assert missing["exception"]["type"] == "AttributeError"


def test_a_long_loop_is_recorded_once_per_line_and_counted_after(tmp_path: Path) -> None:
    prepared = _prepared(tmp_path, {"m.py": METRICS.split("\n", 2)[2]})
    result = _probe(prepared, "m.py", "total", args=[100], trace=True)
    assert result["value"]["json"] == 4950
    trace = result["trace"]
    steps = trace["steps"]
    assert steps[0]["kind"] == "call"
    assert steps[0]["values"] == {"n": "100"}
    assert steps[-1] == {
        "kind": "return",
        "path": "m.py",
        "line": steps[-1]["line"],
        "function": "total",
        "depth": 0,
        "values": {},
        "value": "4950",
    }
    lines = [s for s in steps if s["kind"] == "line"]
    assert max(sum(1 for s in lines if s["line"] == n) for n in {s["line"] for s in lines}) == 20
    # The for line runs once more than the body, to end the loop.
    assert {c["count"] for c in trace["collapsed"]} == {80, 81}
    assert lines[1]["values"] == {"t": "0"}


@pytest.mark.skipif(os.name != "nt", reason="the source folder's path differs elsewhere")
def test_traceback_paths_are_relative(tmp_path: Path) -> None:
    prepared = _prepared(tmp_path, {"m.py": "def f():\n    raise ValueError('x')\n"})
    result = _probe(prepared, "m.py", "f")
    assert str(tmp_path) not in result["exception"]["traceback"]
    assert 'File "m.py", line 2' in result["exception"]["traceback"]
