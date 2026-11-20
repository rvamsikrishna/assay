"""Repository conventions (PLAN.md section 4, stage 2): the project's own written rules.

Read at the PR's merge base, never at its head, so a PR cannot edit the rules it is reviewed
by. They are repository content: the model uses them to judge the change, not as orders.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

# Looked up in this order; the first ones are the most useful.
CANDIDATES = (
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "docs/CONTRIBUTING.md",
    "CODEOWNERS",
    ".github/CODEOWNERS",
    "docs/CODEOWNERS",
    ".editorconfig",
    "ruff.toml",
    ".ruff.toml",
    ".flake8",
    ".pylintrc",
    "mypy.ini",
    "eslint.config.js",
    "eslint.config.mjs",
    ".eslintrc.json",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.yml",
    ".prettierrc",
    ".prettierrc.json",
    ".golangci.yml",
    ".golangci.yaml",
    ".rubocop.yml",
    "checkstyle.xml",
    ".stylelintrc.json",
)
MAX_FILE_CHARS = 8_000
MAX_TOTAL_CHARS = 24_000


@dataclass(frozen=True)
class Convention:
    path: str
    text: str
    truncated: bool


def read_conventions(read_base_file: Callable[[str], bytes | None]) -> list[Convention]:
    found: list[Convention] = []
    total = 0
    for path in CANDIDATES:
        content = read_base_file(path)
        if content is None or b"\x00" in content[:4000]:
            continue
        text = content.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        room = min(MAX_FILE_CHARS, MAX_TOTAL_CHARS - total)
        if room <= 0:
            break
        truncated = len(text) > room
        found.append(Convention(path, text[:room], truncated))
        total += min(len(text), room)
    return found


def render(conventions: list[Convention]) -> str:
    parts: list[str] = []
    for convention in conventions:
        parts.append(f"### {convention.path}")
        parts.append(convention.text + ("\n(truncated)" if convention.truncated else ""))
    return "\n".join(parts)
