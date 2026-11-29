"""The built-in Python adapter (PLAN.md section 6).

Functions are found by parsing the file with `ast`, which reads the code without running it:
top-level functions and the methods of top-level classes can be probed; nested functions are
listed but cannot. The environment is the official Python image, with the packages named in
requirements.txt or pyproject.toml installed. Editable installs, local paths and includes are
left out, because the build folder only holds those manifests.
"""

from __future__ import annotations

import ast
import re
import tomllib
from importlib.resources import files
from typing import Final

from assay.probe.plugins import (
    HARNESS,
    SRC,
    ConformanceFixture,
    EnvSpec,
    FunctionInfo,
    HarnessFiles,
    RepoFiles,
)
from assay.probe.protocol import PROTOCOL_VERSION

DEFAULT_PYTHON: Final = "3.12"
SUPPORTED_PYTHON: Final = ("3.8", "3.9", "3.10", "3.11", "3.12", "3.13", "3.14")
_VERSION_RE = re.compile(r"^\s*(?:python-|cpython-)?(3\.\d+)")
_REQUIREMENT_SKIP = ("-e", "--editable", "-r", "--requirement", "-c", "--constraint", ".", "/")
_MAX_SIGNATURE = 400


def _harness_source() -> bytes:
    return (files("assay.probe") / "resources" / "python_harness.py.txt").read_bytes()


def _decode(content: bytes | None) -> str:
    return content.decode("utf-8", errors="replace") if content is not None else ""


def python_version(repo: RepoFiles) -> str:
    """From .python-version, else the lowest version requires-python allows, else 3.12."""
    match = _VERSION_RE.match(_decode(repo.read(".python-version")))
    if match and match.group(1) in SUPPORTED_PYTHON:
        return match.group(1)
    project = _pyproject(repo).get("project", {})
    requires = str(project.get("requires-python", "")) if isinstance(project, dict) else ""
    found = re.search(r">=\s*(3\.\d+)", requires)
    if found and found.group(1) in SUPPORTED_PYTHON:
        # The newest the project allows is likelier to have wheels; prefer the default when
        # it is allowed.
        lowest = found.group(1)
        return DEFAULT_PYTHON if _minor(lowest) <= _minor(DEFAULT_PYTHON) else lowest
    return DEFAULT_PYTHON


def _minor(version: str) -> int:
    return int(version.split(".")[1])


def _pyproject(repo: RepoFiles) -> dict[str, object]:
    content = repo.read("pyproject.toml")
    if content is None:
        return {}
    try:
        return tomllib.loads(_decode(content))
    except tomllib.TOMLDecodeError:
        return {}


# A version-control requirement: "git+https://...", "hg+ssh://..." and the like.
_VCS_RE: Final = re.compile(r"^(git|hg|svn|bzr)\+", re.IGNORECASE)


def requirement_lines(text: str) -> list[str]:
    """Requirement lines that are safe to install: packages by name from the public index.

    The install runs while the image is built, with network access, so the PR must not choose
    where packages come from: options (an --index-url of its own, among others), version-control
    and direct-URL requirements, and local paths are all left out.
    """
    kept = []
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#") or line.startswith(_REQUIREMENT_SKIP):
            continue
        if line.startswith("-") or "://" in line or line.startswith("file:"):
            continue
        if _VCS_RE.match(line) or "@" in line.split(";", 1)[0]:
            continue
        kept.append(line)
    return kept


def _poetry(dependencies: object) -> list[str]:
    if not isinstance(dependencies, dict):
        return []
    # Poetry's version syntax differs from pip's; the names are enough to get a working set.
    return [str(name) for name in dependencies if str(name).lower() != "python"]


def requirements(repo: RepoFiles) -> tuple[list[str], list[str]]:
    """The requirement lines to install, and the files they came from."""
    lines: list[str] = []
    sources: list[str] = []
    for name in ("requirements.txt", "requirements/base.txt", "requirements/prod.txt"):
        content = repo.read(name)
        if content is not None:
            lines += requirement_lines(_decode(content))
            sources.append(name)
    pyproject = _pyproject(repo)
    project = pyproject.get("project")
    if isinstance(project, dict):
        deps = project.get("dependencies")
        if isinstance(deps, list) and deps:
            lines += [str(d) for d in deps]
            sources.append("pyproject.toml")
    tool = pyproject.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    if isinstance(poetry, dict):
        names = _poetry(poetry.get("dependencies"))
        if names:
            lines += names
            sources.append("pyproject.toml (Poetry)")
    unique = list(dict.fromkeys(lines))
    return unique, list(dict.fromkeys(sources))


def _signature(lines: list[str], node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    end = node.body[0].lineno - 1 if node.body else node.lineno
    text = " ".join(line.strip() for line in lines[node.lineno - 1 : max(end, node.lineno)])
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= _MAX_SIGNATURE else text[:_MAX_SIGNATURE] + "…"


def _function(
    path: str,
    lines: list[str],
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    qualname: str,
    blocked: str = "",
) -> FunctionInfo:
    start = min([d.lineno for d in node.decorator_list] + [node.lineno])
    return FunctionInfo(
        path=path,
        qualname=qualname,
        line=start,
        end_line=node.end_lineno or node.lineno,
        signature=_signature(lines, node),
        language="python",
        doc=(ast.get_docstring(node) or "")[:500],
        blocked=blocked,
    )


def _nested(
    path: str, lines: list[str], parent: ast.AST, prefix: str, found: list[FunctionInfo]
) -> None:
    for node in ast.walk(parent):
        if node is parent:
            continue
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found.append(_function(path, lines, node, f"{prefix}.{node.name}", "a nested function"))


def find_functions(path: str, source: str) -> list[FunctionInfo]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    found: list[FunctionInfo] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found.append(_function(path, lines, node, node.name))
            _nested(path, lines, node, node.name, found)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    qualname = f"{node.name}.{item.name}"
                    found.append(_function(path, lines, item, qualname))
                    _nested(path, lines, item, qualname, found)
    return sorted(found, key=lambda f: f.line)


_FIXTURE = """import os
import _socket
import socket

from fixture import notifier


class Boom(Exception):
    pass


def add(a, b):
    return a + b


def fail():
    raise Boom("boom")


def spin():
    while True:
        pass


def reach():
    socket.create_connection(("example.com", 443), timeout=5)


def raw_reach():
    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    sock.settimeout(5)
    sock.connect(("93.184.215.14", 443))


def write_file():
    with open(os.path.join(os.path.dirname(__file__), "written.txt"), "w") as handle:
        handle.write("x")


def shout(text):
    print(text)
    return len(text)


def notify_twice():
    notifier.send("hello")
    notifier.send("hello")


def loop(n):
    total = 0
    for i in range(n):
        total += i
    return total
"""

_NOTIFIER = """def send(message):
    raise RuntimeError("the real notifier must not run in a probe")
"""


class PythonAdapter:
    name = "python"
    label = "Python"
    version = "1"
    protocol_version = PROTOCOL_VERSION
    can_trace = True
    extensions: tuple[str, ...] = (".py",)

    def detects(self, files: RepoFiles) -> bool:
        return any(
            files.exists(name)
            for name in ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg")
        )

    def environment(self, files: RepoFiles) -> EnvSpec:
        version = python_version(files)
        lines, sources = requirements(files)
        install: tuple[str, ...] = ()
        build_files: dict[str, bytes] = {}
        if lines:
            build_files["assay-requirements.txt"] = ("\n".join(lines) + "\n").encode()
            install = (
                # Built wheels only: a source package runs its own setup code to install.
                "pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: "
                "-r /work/assay-requirements.txt",
            )
        packages = f"{len(lines)} package{'' if len(lines) == 1 else 's'}"
        summary = f"Python {version}" + (
            f", {packages} from {' and '.join(sources)} (built wheels only)"
            if lines
            else ", no dependencies found"
        )
        return EnvSpec(
            base_image=f"python:{version}-slim",
            install=install,
            files=build_files,
            summary=summary,
        )

    def functions(self, path: str, source: str) -> list[FunctionInfo]:
        return find_functions(path, source)

    def harness(self) -> HarnessFiles:
        return HarnessFiles(
            files={"assay_probe.py": _harness_source()},
            command=("python", "-I", "-X", "utf8", f"{HARNESS}/assay_probe.py", SRC),
        )

    def conformance_fixture(self) -> ConformanceFixture:
        return ConformanceFixture(
            files={
                "fixture/__init__.py": b"",
                "fixture/cases.py": _FIXTURE.encode(),
                "fixture/notifier.py": _NOTIFIER.encode(),
                "requirements.txt": b"",
            },
            path="fixture/cases.py",
            stub_target="fixture.cases.notifier.send",
            error_type="fixture.cases.Boom",
        )
