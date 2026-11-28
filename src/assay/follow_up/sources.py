"""Which findings you raised with your points. No imports from the pipeline, so tracking can
use it (pipeline.tracking carries your findings forward)."""

from __future__ import annotations

from typing import Any, Final

POINTS_AGENT: Final = "your-points"


def is_yours(sources: list[Any]) -> bool:
    """Whether a finding came from your points (its sources, as stored on the finding)."""
    return any(isinstance(s, dict) and s.get("agent") == POINTS_AGENT for s in sources)
