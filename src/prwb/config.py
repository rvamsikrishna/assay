"""Static defaults and process settings. User-editable settings will live in the database."""

from __future__ import annotations

import os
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


def default_static_dir() -> Path:
    """The built frontend, next to the source tree (frontend/dist)."""
    return Path(__file__).resolve().parents[2] / "frontend" / "dist"


def default_data_dir() -> Path:
    override = os.environ.get("PRWB_DATA_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".local" / "share") / "prwb"


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=default_data_dir)
    host: str = "127.0.0.1"
    port: int = 8765
    max_concurrent_llm_calls: int = 4
    specialist_model: str = DEFAULT_MODELS["specialist"]
    small_model: str = DEFAULT_MODELS["triage"]
    review_effort: str = "high"
    review_max_tokens: int = 64000
    verifier_model: str = DEFAULT_MODELS["verifier"]
    verify_effort: str = "medium"
    # Findings of medium severity or above are verified, most severe first, up to this many.
    max_verifications: int = 10
    # How to start PR-Agent; None means the app's own environment (prwb pr-agent install).
    pr_agent_command: tuple[str, ...] | None = None
    # Above this many characters of diff, the PR is not sent in one pack (PLAN.md section 4).
    max_context_chars: int = 400_000
    # How to start the user's Claude Code, when they choose it as the model source.
    claude_code_command: tuple[str, ...] = ("claude",)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "prwb.sqlite3"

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
