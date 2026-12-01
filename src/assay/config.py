"""Static defaults and process settings. User-editable settings will live in the database."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

GITHUB_API_URL: Final = "https://api.github.com"
GITHUB_WEB_URL: Final = "https://github.com"
GITHUB_API_VERSION: Final = "2022-11-28"

# Model per role (PLAN.md section 2, "Models"). Each will be configurable.
DEFAULT_MODELS: Final[dict[str, str]] = {
    "triage": "claude-haiku-5-5",
    "specialist": "claude-sonnet-5-5",
    "verifier": "claude-opus-5-5",
}


# Where a release wheel carries the built frontend, inside the package (scripts/build_release.py).
PACKAGED_FRONTEND: Final = "frontend_dist"


def default_static_dir() -> Path:
    """The built frontend: frontend/dist in a source checkout, else the copy in the package.

    A checkout always uses its own build, so a stale packaged copy can never shadow it.
    """
    package = Path(__file__).resolve().parent
    root = package.parents[1]
    if (root / "pyproject.toml").is_file():
        return root / "frontend" / "dist"
    return package / PACKAGED_FRONTEND


def _data_base() -> Path:
    """The per-user data folder of each OS: LOCALAPPDATA, Application Support or XDG."""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    xdg = os.environ.get("XDG_DATA_HOME")
    # The XDG spec says to ignore a relative path.
    if xdg and Path(xdg).is_absolute():
        return Path(xdg)
    return Path.home() / ".local" / "share"


def default_data_dir() -> Path:
    override = os.environ.get("ASSAY_DATA_DIR")
    if override:
        return Path(override)
    return _data_base() / "assay"


class LegacyDataError(Exception):
    """The data folder of the app's old name could not be moved."""


def adopt_legacy_data_dir() -> Path | None:
    """Move the data folder from the app's old name (prwb) to the new one, once.

    Does nothing when ASSAY_DATA_DIR is set or there is nothing of the old name left.
    Returns the new folder when something was moved. Each part is retried on the next start
    if it fails, so a half-done move cannot leave the app on a fresh, empty database.
    """
    if os.environ.get("ASSAY_DATA_DIR"):
        return None
    old, new = _data_base() / "prwb", _data_base() / "assay"
    moved = False
    try:
        if not new.exists() and old.is_dir():
            old.rename(new)
            moved = True
        # The database and its -wal, -shm and backup files: prwb.sqlite3* -> assay.sqlite3*.
        if new.is_dir() and not (new / "assay.sqlite3").exists():
            for path in new.glob("prwb.*"):
                path.rename(new / ("assay." + path.name.removeprefix("prwb.")))
                moved = True
    except OSError as exc:
        raise LegacyDataError(
            f"could not move {old} to {new} ({exc}). Stop any running `prwb serve` and try again."
        ) from exc
    return new if moved else None


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=default_data_dir)
    host: str = "127.0.0.1"
    port: int = 8765
    max_concurrent_llm_calls: int = 4
    specialist_model: str = DEFAULT_MODELS["specialist"]
    # The combined call that asks several reviewers at once (review.effort, low and medium).
    combined_model: str = DEFAULT_MODELS["specialist"]
    # Off, every agent is asked on its own at any review effort (the bench can compare both).
    combine_reviewers: bool = True
    small_model: str = DEFAULT_MODELS["triage"]
    # How hard each reviewer thinks. Thinking is output, the most expensive part of a call;
    # high spent far more for the same findings.
    review_effort: str = "medium"
    review_max_tokens: int = 64000
    # Reviewers that read code with tools (pipeline.tool_review): "all" for every reviewer
    # call, "groups" only for a large PR reviewed in lean groups, "off" for none; and how many
    # rounds of tool calls each may make. In a group, reading code replaces the rest of the PR
    # that is no longer sent. For a PR that fits one pack, two paired trials on AACR-Bench
    # (24 PRs) found no saving and lower line-level recall, so those keep the plain review
    # (docs/research-2026-12-01-review-cost.md).
    reviewer_tools: str = "groups"
    reviewer_tool_turns: int = 8
    # The review effort of a repository whose effort the user has not chosen (review.effort).
    default_repo_effort: str = "medium"
    verifier_model: str = DEFAULT_MODELS["verifier"]
    # A stronger model the tool-using verifier consults before deciding (Claude Code's
    # advisor); empty for none. Through Claude Code only.
    advisor_model: str = ""
    verify_effort: str = "medium"
    # Findings of medium severity or above are verified, most severe first, up to this many.
    max_verifications: int = 10
    # How to start PR-Agent; None means the app's own environment (assay pr-agent install).
    pr_agent_command: tuple[str, ...] | None = None
    # Above this many characters of diff, the PR is not sent in one pack (PLAN.md section 4):
    # it is reviewed in groups. About 45k tokens: a pack is sent to every reviewer.
    max_context_chars: int = 160_000
    # How to start the user's Claude Code, when they choose it as the model source.
    claude_code_command: tuple[str, ...] = ("claude",)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "assay.sqlite3"

    @property
    def mirrors_dir(self) -> Path:
        return self.data_dir / "mirrors"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def claude_code_dir(self) -> Path:
        """An empty working directory for Claude Code runs: no project settings or CLAUDE.md."""
        return self.data_dir / "claude-code"

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.mirrors_dir, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)
