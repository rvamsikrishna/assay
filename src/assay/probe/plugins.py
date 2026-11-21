"""The two plug points of probing, and how plugins are found (PLAN.md section 6, "Plug points").

A language adapter knows one language: whether a repository uses it, how to install its
dependencies, which functions a file defines, and the harness that calls one. A sandbox backend
knows one way to run code in isolation. Plugins are found through Python entry points, so
`uv pip install assay-probe-go` adds a language without changing the app:

    [project.entry-points."assay.probe_adapters"]
    go = "assay_probe_go:GoAdapter"

An entry point names a class (or any callable) that returns the adapter or backend.

The app, not a plugin, decides how a run is isolated: an adapter only supplies a base image,
install commands, harness files and a command, and every backend receives the same fixed
limits. Installed plugins are still trusted code: they run in the app with the user's rights.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Final, Protocol, runtime_checkable

from assay.probe.protocol import PROTOCOL_VERSION, Limits

log = logging.getLogger(__name__)

ADAPTER_GROUP: Final = "assay.probe_adapters"
BACKEND_GROUP: Final = "assay.probe_backends"

# Placeholders in a harness command, replaced by the backend with the paths it mounted.
SRC: Final = "{src}"
HARNESS: Final = "{harness}"


class RepoFiles(Protocol):
    """Read-only access to the repository at the probed commit."""

    def read(self, path: str) -> bytes | None: ...

    def exists(self, path: str) -> bool: ...


@dataclass(frozen=True)
class EnvSpec:
    """What a run's environment is built from.

    `files` are written to the build folder (manifests copied from the repository, or files
    the adapter generated from them) and `install` runs there, in order, with network access.
    Nothing else from the repository is present while installing.
    """

    base_image: str
    install: tuple[str, ...] = ()
    files: dict[str, bytes] = field(default_factory=dict)
    # Shown in the probe panel: "Python 3.12, 4 packages from requirements.txt".
    summary: str = ""


@dataclass(frozen=True)
class HarnessFiles:
    """Files mounted read-only at {harness}, and the command run with {src} as its folder."""

    files: dict[str, bytes]
    command: tuple[str, ...]


@dataclass(frozen=True)
class FunctionInfo:
    """A function a file defines, as an adapter found it, without running anything."""

    path: str
    # What the harness is asked to call: "name", or "Class.method".
    qualname: str
    line: int
    end_line: int
    signature: str
    language: str
    doc: str = ""
    # Why it cannot be probed ("not exported", "nested function"); empty when it can.
    blocked: str = ""

    @property
    def name(self) -> str:
        return self.qualname.rsplit(".", 1)[-1]

    def to_json(self) -> dict[str, object]:
        return {
            "path": self.path,
            "qualname": self.qualname,
            "name": self.name,
            "line": self.line,
            "end_line": self.end_line,
            "signature": self.signature,
            "language": self.language,
            "doc": self.doc,
            "blocked": self.blocked,
        }


@dataclass(frozen=True)
class ConformanceFixture:
    """A small repository in the adapter's language for the conformance kit.

    It must define, in `path`: add(a, b) returning a + b; fail() raising an error named
    `error_type` with message "boom"; spin() looping forever; reach() connecting to
    example.com:443 the usual way for the language; raw_reach() connecting while going around
    anything the harness intercepts; write_file() writing a file next to itself; shout(text)
    printing text and returning its length; notify_twice() calling `stub_target` twice with
    ("hello",); and loop(n) adding up range(n) in a loop.
    """

    files: dict[str, bytes]
    path: str
    stub_target: str
    error_type: str


@runtime_checkable
class LanguageAdapter(Protocol):
    name: str
    label: str
    version: str
    protocol_version: int
    # Whether a run can record a trace for replay.
    can_trace: bool
    extensions: tuple[str, ...]

    def detects(self, files: RepoFiles) -> bool: ...

    def environment(self, files: RepoFiles) -> EnvSpec: ...

    def functions(self, path: str, source: str) -> list[FunctionInfo]: ...

    def harness(self) -> HarnessFiles: ...

    def conformance_fixture(self) -> ConformanceFixture: ...


@dataclass(frozen=True)
class Availability:
    ok: bool
    detail: str


@dataclass(frozen=True)
class SandboxRun:
    image: str
    command: tuple[str, ...]
    source_dir: Path
    harness_dir: Path
    stdin: str
    limits: Limits


@dataclass(frozen=True)
class RunOutput:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int


class SandboxError(Exception):
    """The environment could not be built or the sandbox could not start."""

    def __init__(self, message: str, log_text: str = "") -> None:
        super().__init__(message)
        self.log_text = log_text


@runtime_checkable
class SandboxBackend(Protocol):
    name: str
    label: str
    version: str
    # False for a backend that runs code without isolation; only tests use one.
    isolated: bool

    def available(self) -> Availability: ...

    def prepare(self, env: EnvSpec, key: str, work_dir: Path) -> str:
        """Build (or reuse) the environment; return the image to run. Raises SandboxError."""
        ...

    def run(self, run: SandboxRun) -> RunOutput: ...


@dataclass(frozen=True)
class PluginInfo:
    kind: str  # "adapter" or "backend"
    name: str
    label: str
    version: str
    source: str  # "built in", or the distribution that provides it


@dataclass
class ProbeRegistry:
    adapters: dict[str, LanguageAdapter] = field(default_factory=dict)
    backends: dict[str, SandboxBackend] = field(default_factory=dict)
    sources: dict[tuple[str, str], str] = field(default_factory=dict)
    # Plugins that failed to load, in words, for Settings.
    problems: list[str] = field(default_factory=list)

    def add_adapter(self, adapter: LanguageAdapter, source: str = "built in") -> None:
        if adapter.protocol_version != PROTOCOL_VERSION:
            self.problems.append(
                f"{adapter.name}: speaks probe protocol {adapter.protocol_version}, "
                f"this app speaks {PROTOCOL_VERSION}"
            )
            return
        self.adapters[adapter.name] = adapter
        self.sources[("adapter", adapter.name)] = source

    def add_backend(self, backend: SandboxBackend, source: str = "built in") -> None:
        self.backends[backend.name] = backend
        self.sources[("backend", backend.name)] = source

    def adapter_for(self, path: str) -> LanguageAdapter | None:
        lower = path.lower()
        for adapter in self.adapters.values():
            if lower.endswith(adapter.extensions):
                return adapter
        return None

    def plugins(self) -> list[PluginInfo]:
        found = [
            PluginInfo("adapter", a.name, a.label, a.version, self.sources[("adapter", a.name)])
            for a in self.adapters.values()
        ]
        found += [
            PluginInfo("backend", b.name, b.label, b.version, self.sources[("backend", b.name)])
            for b in self.backends.values()
        ]
        return found


Loader = Callable[[str], list[tuple[str, str, Callable[[], object]]]]


def _entry_points(group: str) -> list[tuple[str, str, Callable[[], object]]]:
    found = []
    for point in entry_points(group=group):
        source = point.dist.name if point.dist is not None else point.module
        found.append((point.name, source, point.load))
    return found


def _built_in(registry: ProbeRegistry) -> None:
    # Imported here: the adapters import this module for the interfaces.
    from assay.probe.python_adapter import PythonAdapter  # noqa: PLC0415
    from assay.probe.sandbox import DockerBackend  # noqa: PLC0415
    from assay.probe.ts_adapter import TypeScriptAdapter  # noqa: PLC0415

    registry.add_adapter(PythonAdapter())
    registry.add_adapter(TypeScriptAdapter())
    registry.add_backend(DockerBackend())


def discover(loader: Loader = _entry_points) -> ProbeRegistry:
    """The built-in adapters and backend, then every installed plugin.

    A plugin that fails to load, or does not have the right shape, is reported, not fatal.
    """
    registry = ProbeRegistry()
    _built_in(registry)
    for name, source, load in loader(ADAPTER_GROUP):
        plugin = _instantiate(registry, name, source, load)
        if isinstance(plugin, LanguageAdapter):
            registry.add_adapter(plugin, source)
        elif plugin is not None:
            registry.problems.append(f"{name} ({source}): not a probe adapter")
    for name, source, load in loader(BACKEND_GROUP):
        plugin = _instantiate(registry, name, source, load)
        if isinstance(plugin, SandboxBackend):
            registry.add_backend(plugin, source)
        elif plugin is not None:
            registry.problems.append(f"{name} ({source}): not a sandbox backend")
    return registry


def _instantiate(
    registry: ProbeRegistry, name: str, source: str, load: Callable[[], object]
) -> object | None:
    try:
        factory = load()
        return factory() if callable(factory) else factory
    except Exception as exc:  # a broken plugin must not stop the app
        log.warning("probe plugin %s failed to load", name, exc_info=True)
        registry.problems.append(f"{name} ({source}): {type(exc).__name__}: {exc}")
        return None
