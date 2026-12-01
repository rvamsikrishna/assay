"""How sure a benchmark number is: bootstrap intervals over PRs, and before-and-after comparison.

A slice of a few dozen PRs moves F1 by several hundredths from one run to the next, so a change
of 0.001 between two runs says nothing. These functions put an interval on each number by
resampling the PRs (the unit that varies) and, for two runs over the same PRs, on the change.

Each PR is summed as counts (references, generated, covered, matched), and precision, recall and
F1 are taken over the summed counts of a resample, as for the whole slice (micro-averaging).
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

RESAMPLES: Final = 2000
# A fixed seed, so the same results give the same intervals.
SEED: Final = 20261129
LEVEL: Final = 0.95
# The review's tokens by kind, as runner.run_usage counts them.
TOKEN_KINDS: Final = ("input", "cache_write", "cache_read", "output")


@dataclass(frozen=True)
class PrCounts:
    """One PR's counts: whole numbers from one run, or their mean over repeated runs."""

    expected: float
    generated: float
    covered: float
    matched_generated: float

    @classmethod
    def from_json(cls, row: Mapping[str, Any]) -> PrCounts:
        return cls(
            float(row["expected"]),
            float(row["generated"]),
            float(row["covered"]),
            float(row["matched_generated"]),
        )

    @classmethod
    def mean(cls, runs: Sequence[PrCounts]) -> PrCounts:
        """The PR's counts averaged over repeated runs of it."""
        n = len(runs)
        return cls(
            sum(r.expected for r in runs) / n,
            sum(r.generated for r in runs) / n,
            sum(r.covered for r in runs) / n,
            sum(r.matched_generated for r in runs) / n,
        )


def metrics(rows: Sequence[PrCounts]) -> dict[str, float]:
    expected = sum(r.expected for r in rows)
    generated = sum(r.generated for r in rows)
    precision = sum(r.matched_generated for r in rows) / generated if generated else 0.0
    recall = sum(r.covered for r in rows) / expected if expected else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = q * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _interval(values: list[float]) -> list[float]:
    tail = (1 - LEVEL) / 2
    return [round(_percentile(values, tail), 3), round(_percentile(values, 1 - tail), 3)]


def intervals(rows: Sequence[PrCounts], resamples: int = RESAMPLES) -> dict[str, list[float]]:
    """A 95% bootstrap interval for precision, recall and F1 over the slice's PRs."""
    if not rows:
        return {name: [0.0, 0.0] for name in ("precision", "recall", "f1")}
    rng = random.Random(SEED)  # noqa: S311 - resampling, not security
    samples: dict[str, list[float]] = {"precision": [], "recall": [], "f1": []}
    for _ in range(resamples):
        drawn = [rows[rng.randrange(len(rows))] for _ in rows]
        for name, value in metrics(drawn).items():
            samples[name].append(value)
    return {name: _interval(values) for name, values in samples.items()}


def compare(
    before: Mapping[str, PrCounts], after: Mapping[str, PrCounts], resamples: int = RESAMPLES
) -> dict[str, Any]:
    """The change from `before` to `after` over the PRs both runs scored, with intervals.

    The same PRs are drawn for both runs in each resample (a paired bootstrap), so differences
    between PRs cancel and only the change between runs is left. `better` is the share of
    resamples in which the change was above zero.
    """
    keys = sorted(set(before) & set(after))
    result: dict[str, Any] = {
        "prs": len(keys),
        "only_before": sorted(set(before) - set(after)),
        "only_after": sorted(set(after) - set(before)),
    }
    if not keys:
        return {**result, "metrics": {}}
    first = metrics([before[k] for k in keys])
    second = metrics([after[k] for k in keys])
    rng = random.Random(SEED)  # noqa: S311 - resampling, not security
    changes: dict[str, list[float]] = {name: [] for name in first}
    for _ in range(resamples):
        drawn = [keys[rng.randrange(len(keys))] for _ in keys]
        a = metrics([before[k] for k in drawn])
        b = metrics([after[k] for k in drawn])
        for name, values in changes.items():
            values.append(b[name] - a[name])
    result["metrics"] = {
        name: {
            "before": round(first[name], 3),
            "after": round(second[name], 3),
            "change": round(second[name] - first[name], 3),
            "interval": _interval(changes[name]),
            "better": round(sum(1 for c in changes[name] if c > 0) / resamples, 3),
        }
        for name in first
    }
    return result


def render_comparison(comparison: Mapping[str, Any]) -> str:
    """The comparison as text: each number before and after, the change and its interval."""
    lines = [f"{comparison['prs']} PR(s) scored in both runs."]
    for side in ("only_before", "only_after"):
        if comparison[side]:
            lines.append(
                f"Left out, scored {side.removeprefix('only_')} only: "
                + ", ".join(comparison[side])
            )
    for name, m in comparison["metrics"].items():
        low, high = m["interval"]
        verdict = "better" if low > 0 else "worse" if high < 0 else "no clear change"
        lines.append(
            f"{name:<9} {m['before']:.3f} -> {m['after']:.3f}  change {m['change']:+.3f} "
            f"(95%: {low:+.3f} to {high:+.3f}; above zero in {m['better']:.0%} of resamples): "
            f"{verdict}"
        )
    return "\n".join(lines)


def half(key: str) -> str:
    """ "tune" or "test", fixed by the PR's key, so a slice splits the same way every time.

    Tune a change on one half and report it on the other; a gain found and measured on the
    same PRs is partly luck.
    """
    return "tune" if hashlib.sha256(key.encode("utf-8")).digest()[0] % 2 == 0 else "test"
