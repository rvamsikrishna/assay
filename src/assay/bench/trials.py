"""Two arms of repeated runs (trials) compared PR by PR: `assay bench compare`.

One run per arm cannot tell a real change from noise: the same slice reviewed twice gives other
findings, and a change of 0.001 in F1 says nothing. So each arm (before and after a change) is
run several times, each trial in its own scratch folder (see assay.bench.runner), and scored as
usual. The comparison then:

- keeps the PRs scored in every trial of both arms, and names the ones left out;
- averages each PR's counts over its arm's trials, so the PR is still the unit that varies;
- for each metric (file-level and line-level, see assay.bench.scoring) gives precision, recall
  and F1 per arm with a 95% interval over the PRs, the paired change between the arms with its
  interval (assay.bench.stats.compare), and each trial's own F1 to show the spread of repeats;
- adds what the change costs: review cost, tokens by kind and findings, per PR and in all.

Relative changes are in percent of the before arm, and None when that is 0. A single results
file per arm is a comparison of two single runs, as before.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from assay.bench.stats import (
    RESAMPLES,
    TOKEN_KINDS,
    PrCounts,
    compare,
    intervals,
    metrics,
)

ARMS: Final = ("before", "after")
# Each metric: its name in results.json, its label, and where a PR row keeps its counts.
METRICS: Final[dict[str, tuple[str, Callable[[Mapping[str, Any]], Mapping[str, Any]]]]] = {
    "file": ("file-level", lambda row: row),
    "line": ("line-level", lambda row: row["line"]),
}
NAMES: Final = ("precision", "recall", "f1")
# What a row lacks when its results.json was scored before the field existed.
_NEEDS: Final = {"line": "line", "tokens": "review_tokens"}

Runs = dict[str, list[Mapping[str, Any]]]


def relative_change(before: float, after: float) -> float | None:
    """The change from `before` to `after` in percent of `before`; None when `before` is 0."""
    return round((after - before) / before * 100, 1) if before else None


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _scored(results: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {row["key"]: row for row in results["prs"]}


def _metric(
    arms: Mapping[str, Runs], trials: Mapping[str, int], pick: Callable[..., Any], resamples: int
) -> dict[str, Any]:
    """One metric for both arms, and the paired change between them."""
    averaged = {
        arm: {
            key: PrCounts.mean([PrCounts.from_json(pick(row)) for row in runs])
            for key, runs in by_key.items()
        }
        for arm, by_key in arms.items()
    }
    values = {arm: metrics(list(rows.values())) for arm, rows in averaged.items()}
    block: dict[str, Any] = {}
    for arm, by_key in arms.items():
        block[arm] = {
            **{name: round(values[arm][name], 3) for name in NAMES},
            "interval": intervals(list(averaged[arm].values()), resamples),
            "trials_f1": [
                round(
                    metrics([PrCounts.from_json(pick(runs[i])) for runs in by_key.values()])["f1"],
                    3,
                )
                for i in range(trials[arm])
            ],
        }
    paired = compare(averaged["before"], averaged["after"], resamples)["metrics"]
    block["paired"] = {
        name: {
            **paired[name],
            "change_pct": relative_change(values["before"][name], values["after"][name]),
        }
        for name in NAMES
    }
    return block


def _usage(by_key: Runs, with_tokens: bool) -> dict[str, Any]:
    """Review cost, tokens and findings, each PR averaged over the arm's trials."""
    count = len(by_key)
    cost = sum(_mean([row["review_cost_usd"] for row in runs]) for runs in by_key.values())
    findings = sum(_mean([row["generated"] for row in runs]) for runs in by_key.values())
    usage: dict[str, Any] = {
        "cost_usd": round(cost, 4),
        "cost_per_pr_usd": round(cost / count, 4),
        "findings_per_pr": round(findings / count, 2),
        "tokens": None,
        "tokens_per_pr": None,
    }
    if with_tokens:
        tokens = {
            kind: round(
                sum(_mean([row["review_tokens"][kind] for row in runs]) for runs in by_key.values())
            )
            for kind in TOKEN_KINDS
        }
        tokens["total"] = sum(tokens.values())
        usage["tokens"] = tokens
        usage["tokens_per_pr"] = {kind: round(n / count) for kind, n in tokens.items()}
    return usage


def _has(arms: Mapping[str, Runs], field: str) -> bool:
    return all(field in row for by_key in arms.values() for runs in by_key.values() for row in runs)


def compare_arms(
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    resamples: int = RESAMPLES,
) -> dict[str, Any]:
    """Compare two arms, each a list of one results.json per trial."""
    scored = {"before": [_scored(t) for t in before], "after": [_scored(t) for t in after]}
    every = [set(trial) for trials in scored.values() for trial in trials]
    keys = sorted(set.intersection(*every)) if every else []
    trials = {arm: len(scored[arm]) for arm in ARMS}
    result: dict[str, Any] = {
        "trials": trials,
        "prs": len(keys),
        "left_out": sorted(set().union(*every) - set(keys)),
        "metrics": {},
        "unavailable": [],
    }
    if not keys:
        return result
    arms: dict[str, Runs] = {
        arm: {key: [trial[key] for trial in scored[arm]] for key in keys} for arm in ARMS
    }
    for metric, (label, pick) in METRICS.items():
        if metric in _NEEDS and not _has(arms, _NEEDS[metric]):
            result["unavailable"].append(label)
            continue
        result["metrics"][metric] = _metric(arms, trials, pick, resamples)
    with_tokens = _has(arms, _NEEDS["tokens"])
    if not with_tokens:
        result["unavailable"].append("tokens")
    usage = {arm: _usage(arms[arm], with_tokens) for arm in ARMS}
    changes: dict[str, Any] = {
        name: relative_change(usage["before"][name], usage["after"][name])
        for name in ("cost_usd", "findings_per_pr")
    }
    if with_tokens:
        changes["tokens"] = {
            kind: relative_change(usage["before"]["tokens"][kind], usage["after"]["tokens"][kind])
            for kind in usage["before"]["tokens"]
        }
    result["usage"] = {**usage, "change_pct": changes}
    return result


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.1f}%"


def _verdict(interval: Sequence[float]) -> str:
    low, high = interval
    return "better" if low > 0 else "worse" if high < 0 else "no clear change"


def _arm_value(arm: Mapping[str, Any], name: str) -> str:
    low, high = arm["interval"][name]
    return f"{arm[name]:.3f} ({low:.3f}-{high:.3f})"


def render_text(comparison: Mapping[str, Any]) -> str:
    """The comparison for the terminal."""
    trials = comparison["trials"]
    lines = [
        f"Before: {trials['before']} trial(s); after: {trials['after']} trial(s). "
        f"{comparison['prs']} PR(s) scored in every trial of both arms; each PR's counts are "
        "averaged over its arm's trials."
    ]
    if comparison["left_out"]:
        lines.append("Left out, not scored in every trial: " + ", ".join(comparison["left_out"]))
    for metric, block in comparison["metrics"].items():
        lines += ["", f"{METRICS[metric][0].capitalize()}:"]
        for name in NAMES:
            m = block["paired"][name]
            low, high = m["interval"]
            lines.append(
                f"  {name:<9} {_arm_value(block['before'], name)} -> "
                f"{_arm_value(block['after'], name)}  change {m['change']:+.3f} "
                f"({_pct(m['change_pct'])}; 95%: {low:+.3f} to {high:+.3f}; above zero in "
                f"{m['better']:.0%} of resamples): {_verdict(m['interval'])}"
            )
        lines.append(
            "  each trial's F1: before "
            + ", ".join(f"{f:.3f}" for f in block["before"]["trials_f1"])
            + "; after "
            + ", ".join(f"{f:.3f}" for f in block["after"]["trials_f1"])
        )
    usage = comparison["usage"]
    before, after, change = usage["before"], usage["after"], usage["change_pct"]
    lines += [
        "",
        f"Review cost: ${before['cost_usd']:.2f} -> ${after['cost_usd']:.2f} in all "
        f"({_pct(change['cost_usd'])}), ${before['cost_per_pr_usd']:.3f} -> "
        f"${after['cost_per_pr_usd']:.3f} per PR.",
        f"Findings per PR: {before['findings_per_pr']:.2f} -> {after['findings_per_pr']:.2f} "
        f"({_pct(change['findings_per_pr'])}).",
    ]
    if before["tokens"] is not None:
        lines.append(
            "Tokens per PR: "
            + "; ".join(
                f"{kind.replace('_', ' ')} {before['tokens_per_pr'][kind]:,} -> "
                f"{after['tokens_per_pr'][kind]:,} ({_pct(change['tokens'][kind])})"
                for kind in before["tokens"]
            )
            + "."
        )
    lines += _unavailable(comparison)
    return "\n".join(lines)


def _unavailable(comparison: Mapping[str, Any]) -> list[str]:
    if not comparison["unavailable"]:
        return []
    return [
        "",
        f"Not in every results file: {', '.join(comparison['unavailable'])}. Score the older "
        "runs again to add them; judgements are cached, so it makes no new judge calls.",
    ]


def render_markdown(comparison: Mapping[str, Any], sources: Mapping[str, Sequence[str]]) -> str:
    """The comparison as a markdown file; `sources` are each arm's results files."""
    trials = comparison["trials"]
    lines = [
        "# Benchmark comparison",
        "",
        f"{comparison['prs']} PR(s) scored in every trial of both arms. Each PR's counts are "
        "averaged over its arm's trials; the change is paired PR by PR, with a 95% bootstrap "
        "interval over the PRs. A change whose interval includes zero may be noise.",
        "",
    ]
    for arm in ARMS:
        lines.append(f"- {arm.capitalize()}, {trials[arm]} trial(s): " + ", ".join(sources[arm]))
    if comparison["left_out"]:
        lines += ["", "Left out, not scored in every trial: " + ", ".join(comparison["left_out"])]
    for metric, block in comparison["metrics"].items():
        lines += [
            "",
            f"## {METRICS[metric][0].capitalize()}",
            "",
            "| | Before | After | Change | Change % | 95% interval of the change | Verdict |",
            "|---|---:|---:|---:|---:|---|---|",
        ]
        for name in NAMES:
            m = block["paired"][name]
            low, high = m["interval"]
            lines.append(
                f"| {name.capitalize() if name != 'f1' else 'F1'} | "
                f"{_arm_value(block['before'], name)} | {_arm_value(block['after'], name)} | "
                f"{m['change']:+.3f} | {_pct(m['change_pct'])} | {low:+.3f} to {high:+.3f} | "
                f"{_verdict(m['interval'])} |"
            )
        lines += [
            "",
            "Each trial's F1: before "
            + ", ".join(f"{f:.3f}" for f in block["before"]["trials_f1"])
            + "; after "
            + ", ".join(f"{f:.3f}" for f in block["after"]["trials_f1"])
            + ".",
        ]
    usage = comparison["usage"]
    before, after, change = usage["before"], usage["after"], usage["change_pct"]
    lines += [
        "",
        "## Cost",
        "",
        "Each PR's numbers are averaged over its arm's trials.",
        "",
        "| | Before | After | Change % |",
        "|---|---:|---:|---:|",
        f"| Review cost, all PRs | ${before['cost_usd']:.2f} | ${after['cost_usd']:.2f} | "
        f"{_pct(change['cost_usd'])} |",
        f"| Review cost per PR | ${before['cost_per_pr_usd']:.3f} | "
        f"${after['cost_per_pr_usd']:.3f} | {_pct(change['cost_usd'])} |",
        f"| Findings per PR | {before['findings_per_pr']:.2f} | {after['findings_per_pr']:.2f} | "
        f"{_pct(change['findings_per_pr'])} |",
    ]
    if before["tokens"] is not None:
        for kind in before["tokens"]:
            label = kind.replace("_", " ").capitalize()
            lines += [
                f"| {label} tokens, all PRs | {before['tokens'][kind]:,} | "
                f"{after['tokens'][kind]:,} | {_pct(change['tokens'][kind])} |",
                f"| {label} tokens per PR | {before['tokens_per_pr'][kind]:,} | "
                f"{after['tokens_per_pr'][kind]:,} | {_pct(change['tokens'][kind])} |",
            ]
    lines += _unavailable(comparison)
    return "\n".join(lines) + "\n"
