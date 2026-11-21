"""A sandbox backend for tests that runs harnesses on this machine, without isolation.

It says so (`isolated = False`), so the conformance kit skips the checks only a real sandbox can
pass. Never registered in the app.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from assay.probe.plugins import HARNESS, SRC, Availability, EnvSpec, RunOutput, SandboxRun

NODE_DIR = Path(os.environ.get("ASSAY_NODE_DIR", r"C:\ProgramData\nvm\v22.23.5"))


def node_executable() -> str | None:
    """Node 22 or later: the TypeScript harness relies on its built-in type stripping."""
    candidates = [str(NODE_DIR / "node.exe"), str(NODE_DIR / "node"), shutil.which("node")]
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        version = subprocess.run(  # noqa: S603 - a fixed node binary
            [candidate, "--version"], capture_output=True, text=True, check=False
        ).stdout.strip()
        if version.startswith("v") and int(version[1:].split(".")[0]) >= 22:
            return candidate
    return None


class LocalBackend:
    name = "local"
    label = "This machine (tests only)"
    version = "1"
    isolated = False

    def __init__(self) -> None:
        self.runs: list[SandboxRun] = []
        self.prepared: list[EnvSpec] = []

    def available(self) -> Availability:
        return Availability(True, "runs on this machine")

    def prepare(self, env: EnvSpec, key: str, work_dir: Path) -> str:
        del key, work_dir
        self.prepared.append(env)
        return "local"

    def _program(self, name: str) -> str:
        if name == "python":
            return sys.executable
        if name in ("node", "tsx"):
            node = node_executable()
            if node is None:
                raise RuntimeError("Node 22 is needed for the TypeScript harness")
            return node
        return name

    def run(self, run: SandboxRun) -> RunOutput:
        self.runs.append(run)
        program, *rest = run.command
        argv = [self._program(program)]
        for part in rest:
            argv.append(
                part.replace(SRC, str(run.source_dir)).replace(HARNESS, str(run.harness_dir))
            )
        env = {
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
        }
        started = time.monotonic()
        try:
            result = subprocess.run(  # noqa: S603 - a harness command from a built-in adapter
                argv,
                input=run.stdin.encode(),
                capture_output=True,
                timeout=run.limits.seconds + 10,
                cwd=run.source_dir,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return RunOutput(
                -1,
                (exc.stdout or b"").decode(errors="replace"),
                (exc.stderr or b"").decode(errors="replace"),
                True,
                int((time.monotonic() - started) * 1000),
            )
        return RunOutput(
            result.returncode,
            result.stdout.decode("utf-8", errors="replace"),
            result.stderr.decode("utf-8", errors="replace"),
            False,
            int((time.monotonic() - started) * 1000),
        )
