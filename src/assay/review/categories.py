"""The nine review headings (PLAN.md section 4)."""

from __future__ import annotations

from typing import Final

CATEGORIES: Final[dict[str, str]] = {
    "security": "Security risks",
    "correctness": "Correctness",
    "design": "Design problems",
    "performance": "Inefficient changes",
    "breaking": "Breaking changes",
    "tests": "Tests",
    "error_handling": "Error handling and observability",
    "dependencies": "Dependencies and config",
    "maintainability": "Maintainability",
}
CATEGORY_SLUGS: Final = tuple(CATEGORIES)
