"""Keep the benchmark out of the user's real data folder.

A benchmark run adds dozens of PRs, mirrors of large repositories and many model calls; none of
it belongs next to the user's own reviews. So every `assay bench` command needs an explicit
scratch folder, and refuses the app's default folder, anything inside it, and any folder that
holds an Assay database the benchmark did not create.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

from assay.config import Settings, default_data_dir

MARKER: Final = "SCRATCH"
_MARKER_TEXT: Final = "This data folder was created by `assay bench` for benchmark runs.\n"


class BenchError(Exception):
    """A benchmark command cannot go on; the message is shown to the user."""


def _protected() -> list[Path]:
    """The app's own data folders: the default, the ASSAY_DATA_DIR override, the old name."""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return [default_data_dir(), root / "assay", root / "prwb"]


def bench_dir(data_dir: Path) -> Path:
    return data_dir / "bench"


def check_scratch(data_dir: Path | None) -> Path:
    """The scratch folder, resolved, once it is known not to be the user's data.

    Marks a new or empty folder as the benchmark's own, so later commands accept it.
    """
    if data_dir is None:
        raise BenchError("give a scratch data folder with --data; the benchmark never uses yours")
    resolved = data_dir.expanduser().resolve()
    for protected in _protected():
        mine = protected.expanduser().resolve()
        if resolved == mine or resolved.is_relative_to(mine):
            raise BenchError(
                f"{data_dir} is Assay's own data folder (or inside it); "
                "give an empty scratch folder with --data instead"
            )
    marker = bench_dir(resolved) / MARKER
    if Settings(data_dir=resolved).db_path.exists() and not marker.is_file():
        raise BenchError(
            f"{data_dir} holds an Assay database that the benchmark did not create; "
            "give an empty scratch folder with --data instead"
        )
    marker.parent.mkdir(parents=True, exist_ok=True)
    if not marker.is_file():
        marker.write_text(_MARKER_TEXT, encoding="utf-8")
    return resolved
