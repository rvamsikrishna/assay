from __future__ import annotations

import shutil
import subprocess

import pytest


def test_installed_command_runs() -> None:
    """The `assay` console script is installed and starts without touching secrets."""
    exe = shutil.which("assay")
    if exe is None:
        pytest.fail("assay console script is not installed; run `uv sync`")
    result = subprocess.run(  # noqa: S603 - fixed arguments, resolved path
        [exe, "secrets", "--help"], capture_output=True, text=True, check=False, timeout=60
    )
    assert result.returncode == 0, result.stderr
    for action in ("setup", "set", "delete", "status", "check"):
        assert action in result.stdout
