"""The conformance kit against the real Docker sandbox.

Slow (it builds images and pulls base images the first time), so it runs only when asked:
ASSAY_DOCKER_TESTS=1 uv run pytest tests/test_probe_docker.py --no-cov
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from assay.probe.conformance import run_conformance, summarise
from assay.probe.plugins import LanguageAdapter
from assay.probe.python_adapter import PythonAdapter
from assay.probe.sandbox import DockerBackend
from assay.probe.ts_adapter import TypeScriptAdapter

pytestmark = pytest.mark.skipif(
    os.environ.get("ASSAY_DOCKER_TESTS") != "1", reason="set ASSAY_DOCKER_TESTS=1 to run"
)


@pytest.mark.parametrize("adapter", [PythonAdapter(), TypeScriptAdapter()], ids=["python", "ts"])
def test_the_conformance_kit_passes_in_docker(adapter: LanguageAdapter, tmp_path: Path) -> None:
    backend = DockerBackend()
    assert backend.available().ok
    checks = run_conformance(adapter, backend, tmp_path)
    ok, words = summarise(checks)
    assert ok, "\n".join(str(c) for c in checks)
    assert "0 skipped" in words
