"""The built-in sandbox backend: Docker (PLAN.md section 6, "The sandbox").

Every run gets a new container with no network, a read-only root, the head commit and the
harness mounted read-only, a non-root user, all capabilities dropped, no new privileges, and
limits on memory, processes, CPU and time. Only a small fixed set of environment variables is
passed, none of them from the app's own environment, so no secret can reach the sandbox.

Dependencies are installed by `docker build` from the adapter's base image, install commands
and manifest files. That step has network access but no access to the repository beyond those
files, and none to the user's files or secrets. Images are tagged by a hash of everything that
went into them, so an unchanged lockfile reuses the image.
"""

from __future__ import annotations

import re
import subprocess
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

from assay.probe.plugins import (
    HARNESS,
    SRC,
    Availability,
    EnvSpec,
    RunOutput,
    SandboxError,
    SandboxRun,
)

IMAGE_PREFIX: Final = "assay-probe"
SRC_MOUNT: Final = "/work/src"
HARNESS_MOUNT: Final = "/work/harness"
BUILD_SECONDS: Final = 1200.0
# Starting and removing a container, on top of the run's own time limit.
START_SECONDS: Final = 10.0
_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,199}$")
_TAG_KEY_RE = re.compile(r"^[a-f0-9]{12,64}$")
# The only writable folder in a run, inside the container (not on this machine).
CONTAINER_TMP: Final = "/tmp"  # noqa: S108 - a path inside the container
# Passed to every run. Nothing from the app's environment is.
RUN_ENV: Final = {
    "HOME": CONTAINER_TMP,
    "TMPDIR": CONTAINER_TMP,
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
    "PYTHONIOENCODING": "utf-8",
    "NO_COLOR": "1",
    "NODE_ENV": "test",
    "LANG": "C.UTF-8",
}


@dataclass(frozen=True)
class Completed:
    code: int
    stdout: str
    stderr: str
    timed_out: bool


ProcessRunner = Callable[[Sequence[str], str | None, float], Completed]


def run_process(argv: Sequence[str], stdin: str | None, timeout: float) -> Completed:
    try:
        result = subprocess.run(  # noqa: S603 - fixed executable, argument list (no shell)
            list(argv),
            input=stdin.encode("utf-8") if stdin is not None else None,
            capture_output=True,
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        return Completed(-1, _decode(exc.stdout), _decode(exc.stderr), True)
    return Completed(result.returncode, _decode(result.stdout), _decode(result.stderr), False)


def _decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="replace")


def check_image(image: str) -> str:
    if not _IMAGE_RE.match(image):
        raise SandboxError(f"not a valid image name: {image!r}")
    return image


def check_relative(path: str) -> str:
    """A path inside the build folder: relative, without .. or drive letters."""
    pure = PurePosixPath(path)
    if not path or pure.is_absolute() or ".." in pure.parts or ":" in path or "\\" in path:
        raise SandboxError(f"not a safe file name for the build: {path!r}")
    return str(pure)


def dockerfile(env: EnvSpec) -> str:
    lines = [f"FROM {check_image(env.base_image)}", "WORKDIR /work"]
    if env.files:
        lines.append("COPY files/ /work/")
    for command in env.install:
        if "\n" in command:
            raise SandboxError("an install command must be one line")
        lines.append(f"RUN {command}")
    # The runs use a non-root user, who must be able to read what was installed.
    lines.append("RUN chmod -R a+rX /work")
    return "\n".join(lines) + "\n"


def _mount(source: Path, target: str) -> str:
    text = str(source.resolve())
    if "," in text or "=" in text:
        raise SandboxError(f"the folder {text} cannot be mounted: rename it without , or =")
    return f"type=bind,source={text},target={target},readonly"


def run_arguments(run: SandboxRun, name: str) -> list[str]:
    """The full `docker run` command. Built here, never by a plugin."""
    limits = run.limits
    argv = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--name",
        name,
        "--label",
        f"{IMAGE_PREFIX}=1",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "65534:65534",
        "--pids-limit",
        str(limits.processes),
        "--memory",
        f"{limits.memory_mb}m",
        "--memory-swap",
        f"{limits.memory_mb}m",
        "--cpus",
        str(limits.cpus),
        "--ulimit",
        "nofile=256:256",
        "--tmpfs",
        f"{CONTAINER_TMP}:rw,nosuid,nodev,size={limits.tmp_mb}m",
        "--mount",
        _mount(run.source_dir, SRC_MOUNT),
        "--mount",
        _mount(run.harness_dir, HARNESS_MOUNT),
        "--workdir",
        SRC_MOUNT,
        "--init",
    ]
    for key, value in RUN_ENV.items():
        argv += ["--env", f"{key}={value}"]
    argv.append(check_image(run.image))
    argv += [part.replace(SRC, SRC_MOUNT).replace(HARNESS, HARNESS_MOUNT) for part in run.command]
    return argv


class DockerBackend:
    name = "docker"
    label = "Docker"
    version = "1"
    isolated = True

    def __init__(self, runner: ProcessRunner = run_process) -> None:
        self._run = runner

    def available(self) -> Availability:
        try:
            result = self._run(["docker", "version", "--format", "{{.Server.Version}}"], None, 15.0)
        except FileNotFoundError:
            return Availability(False, "Docker is not installed.")
        if result.timed_out:
            return Availability(False, "Docker did not answer. Is Docker Desktop running?")
        if result.code != 0 or not result.stdout.strip():
            return Availability(False, "Docker is installed but not running. Start Docker Desktop.")
        return Availability(True, f"Docker {result.stdout.strip()}")

    def image_exists(self, tag: str) -> bool:
        return self._run(["docker", "image", "inspect", tag], None, 30.0).code == 0

    def prepare(self, env: EnvSpec, key: str, work_dir: Path) -> str:
        if not _TAG_KEY_RE.match(key):
            raise SandboxError("the environment key must be a hex hash")
        tag = f"{IMAGE_PREFIX}:{key[:24]}"
        if self.image_exists(tag):
            return tag
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "Dockerfile").write_text(dockerfile(env), encoding="utf-8", newline="\n")
        for rel, content in env.files.items():
            target = work_dir / "files" / check_relative(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        try:
            result = self._run(
                ["docker", "build", "--label", f"{IMAGE_PREFIX}=1", "-t", tag, str(work_dir)],
                None,
                BUILD_SECONDS,
            )
        except FileNotFoundError as exc:
            raise SandboxError("Docker is not installed.") from exc
        if result.timed_out:
            raise SandboxError("Installing the dependencies took too long.", result.stderr)
        if result.code != 0:
            raise SandboxError(
                "Installing the dependencies failed.", (result.stdout + result.stderr)[-20_000:]
            )
        return tag

    def run(self, run: SandboxRun) -> RunOutput:
        name = f"{IMAGE_PREFIX}-{uuid.uuid4().hex[:12]}"
        argv = run_arguments(run, name)
        started = time.monotonic()
        try:
            result = self._run(argv, run.stdin, run.limits.seconds + START_SECONDS)
        except FileNotFoundError as exc:
            raise SandboxError("Docker is not installed.") from exc
        duration = int((time.monotonic() - started) * 1000)
        if result.timed_out:
            # The client stopped waiting; the container may still run. Remove it.
            self._run(["docker", "rm", "-f", name], None, 30.0)
        elif result.code == 125:
            raise SandboxError("Docker could not start the sandbox.", result.stderr)
        return RunOutput(result.code, result.stdout, result.stderr, result.timed_out, duration)
