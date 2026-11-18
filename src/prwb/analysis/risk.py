"""Risk ranking for the dashboard (PLAN.md section 6, Phase 2).

A rule-based score from 0 to 100, built only from signals and findings already collected, so it
costs nothing and is the same every time. It orders the queue; it does not judge the PR.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_SIZE_POINTS = {"XS": 0, "S": 5, "M": 12, "L": 20, "XL": 30}
_AREA_POINTS = {
    "auth": 15,
    "migrations": 15,
    "infrastructure": 10,
    "ci": 8,
    "dependencies": 8,
}
_AREA_CAP = 30
_SEVERITY_POINTS = {"critical": 25, "high": 15, "medium": 5, "low": 1, "nit": 0}
_FINDING_CAP = 40
_CI_POINTS = {"failure": 10, "pending": 3}
_NO_TESTS_POINTS = 5


@dataclass(frozen=True)
class RiskPart:
    reason: str
    points: int


def risk_parts(signals: Mapping[str, Any], open_severities: Iterable[str]) -> list[RiskPart]:
    """The contributions to the score, largest first, for display next to it."""
    parts: list[RiskPart] = []
    size = str(signals.get("size", "XS"))
    if _SIZE_POINTS.get(size, 0):
        parts.append(RiskPart(f"size {size}", _SIZE_POINTS[size]))

    areas = signals.get("sensitive") or {}
    area_points = sum(_AREA_POINTS.get(area, 0) for area in areas)
    if area_points:
        parts.append(RiskPart(f"touches {', '.join(sorted(areas))}", min(area_points, _AREA_CAP)))

    severities = list(open_severities)
    finding_points = sum(_SEVERITY_POINTS.get(s, 0) for s in severities)
    if finding_points:
        parts.append(
            RiskPart(f"{len(severities)} open finding(s)", min(finding_points, _FINDING_CAP))
        )

    ci = signals.get("ci_status")
    if isinstance(ci, str) and ci in _CI_POINTS:
        parts.append(RiskPart(f"CI {ci}", _CI_POINTS[ci]))

    changed_code = int(signals.get("additions", 0)) + int(signals.get("deletions", 0)) > 0
    if changed_code and not signals.get("test_files"):
        parts.append(RiskPart("no test files changed", _NO_TESTS_POINTS))

    return sorted(parts, key=lambda p: -p.points)


def risk_score(signals: Mapping[str, Any], open_severities: Iterable[str]) -> int:
    return min(100, sum(p.points for p in risk_parts(signals, open_severities)))
