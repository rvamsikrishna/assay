"""Static defaults. User-editable settings will live in the database."""

from __future__ import annotations

from typing import Final

GITHUB_API_URL: Final = "https://api.github.com"
GITHUB_API_VERSION: Final = "2022-11-28"

# Model per role (PLAN.md section 2, "Models"). Each will be configurable.
DEFAULT_MODELS: Final[dict[str, str]] = {
    "triage": "claude-haiku-5-5",
    "specialist": "claude-sonnet-5-5",
    "verifier": "claude-opus-5-5",
}
