"""Preparing an environment and making one call in it.

`prepare` builds (or reuses) the environment for a language in a repository and writes the
harness; `call` sends one request and reads the result. Neither touches the database, so the
conformance kit and the probe jobs share them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from assay.probe.plugins import LanguageAdapter, RepoFiles, SandboxBackend, SandboxRun
from assay.probe.protocol import ProbeRequest, read_result
from assay.probe.workspace import environment_key, harness_dir, probe_dir


@dataclass(frozen=True)
class Prepared:
    adapter: LanguageAdapter
    backend: SandboxBackend
    image: str
    source_dir: Path
    harness_dir: Path
    summary: str


def prepare(
    adapter: LanguageAdapter,
    backend: SandboxBackend,
    repo: RepoFiles,
    source_dir: Path,
    data_dir: Path,
) -> Prepared:
    """Raises SandboxError when the environment cannot be built."""
    env = adapter.environment(repo)
    key = environment_key(adapter, env)
    image = backend.prepare(env, key, probe_dir(data_dir) / "build" / key[:24])
    return Prepared(
        adapter=adapter,
        backend=backend,
        image=image,
        source_dir=source_dir,
        harness_dir=harness_dir(adapter, data_dir),
        summary=env.summary,
    )


def call(prepared: Prepared, request: ProbeRequest) -> dict[str, object]:
    """One call in the sandbox. Raises SandboxError when the sandbox cannot start."""
    harness = prepared.adapter.harness()
    output = prepared.backend.run(
        SandboxRun(
            image=prepared.image,
            command=harness.command,
            source_dir=prepared.source_dir,
            harness_dir=prepared.harness_dir,
            stdin=request.to_json(),
            limits=request.limits,
        )
    )
    return read_result(
        output.stdout,
        output.stderr,
        exit_code=output.exit_code,
        timed_out=output.timed_out,
        duration_ms=output.duration_ms,
    )
