"""`assay bench score`: judge the generated comments and compute precision, recall and F1.

The metric is AACR-Bench's current default, "file-level semantic coverage", adapted from
`evaluate_file_level_semantics` in evaluation/judge.py and docs/metrics.md at
github.com/alibaba/aacr-bench commit c99d126f17ada739d2b4d51d814b6c62a2aa4ab9 (Apache-2.0, see
NOTICE):

1. Reference and generated comments are grouped by normalised file path; diff side and line
   numbers are not filters, only context for the judge.
2. Each generated comment gets one judge call against the numbered list of every reference
   comment in the same file, and may cover several of them. A generated comment on a file
   with no reference comments covers nothing, without a call.
3. Greedy deduplication: in generation order, a generated comment counts toward precision only
   if it covers at least one reference not covered before it.

Precision = matched generated / generated; recall = covered references / references;
F1 = 2PR / (P + R), 0 when both are 0. PRs whose run failed or whose judgements are incomplete
are reported as missing and left out of every denominator. Rates are rounded to 3 places.

The original walks generated comments grouped by file; as references never span files, the
greedy count is the same as in plain generation order, which is what is used here.

Unanchored findings (the quote the agent gave was not found in the code) are left out by
default: the app demotes them as possibly invented, and a reviewer would not post them.
`include_unanchored` counts them; results.json records the mode and how many were left out.

Per agent, the same sums are taken over the comments that agent raised (a finding several
agents raised counts for each), against all the PR's references.

Judgements are cached in <slice>/judgements/<key>.json by what they depend on (prompt version,
model, texts), so a score interrupted or repeated asks only for what is missing.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from assay.bench.dataset import BenchPr, Reference, read_json, write_json
from assay.bench.guard import BenchError
from assay.bench.judge import Generated, JudgeError, Judgement, cache_key, judge
from assay.bench.runner import SLICE_MANIFEST, run_file, run_usage, slice_dir
from assay.services import Services

RESULTS: Final = "results.json"
REPORT: Final = "report.md"
Log = Callable[[str], None]


def _rate(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


@dataclass
class Counts:
    expected: int = 0
    generated: int = 0
    covered: int = 0
    matched_generated: int = 0

    @property
    def precision(self) -> float:
        return _rate(self.matched_generated, self.generated)

    @property
    def recall(self) -> float:
        return _rate(self.covered, self.expected)

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def add(self, other: Counts) -> None:
        self.expected += other.expected
        self.generated += other.generated
        self.covered += other.covered
        self.matched_generated += other.matched_generated

    def to_json(self) -> dict[str, Any]:
        return {
            "expected": self.expected,
            "generated": self.generated,
            "covered": self.covered,
            "matched_generated": self.matched_generated,
            "precision": round(self.precision, 3),
            "recall": round(self.recall, 3),
            "f1": round(self.f1, 3),
        }


@dataclass(frozen=True)
class PrScore:
    counts: Counts
    # Per generated comment: whether it covered a reference nothing before it had.
    hit_new: list[bool] = field(default_factory=list)


def score_pr(expected: int, matches: Sequence[Sequence[int]]) -> PrScore:
    """Score one PR from what each generated comment covers, in generation order.

    `matches[i]` holds the indices of the references generated comment i covers.
    """
    covered: set[int] = set()
    hit_new: list[bool] = []
    for matched in matches:
        new = set(matched) - covered
        hit_new.append(bool(new))
        covered |= set(matched)
    return PrScore(
        Counts(
            expected=expected,
            generated=len(matches),
            covered=len(covered),
            matched_generated=sum(hit_new),
        ),
        hit_new,
    )


def by_agent(
    generated: Sequence[Generated], matches: Sequence[Sequence[int]], expected: int
) -> dict[str, Counts]:
    agents = sorted({agent for g in generated for agent in g.agents})
    return {
        agent: score_pr(
            expected, [m for g, m in zip(generated, matches, strict=True) if agent in g.agents]
        ).counts
        for agent in agents
    }


def references_by_path(references: list[Reference]) -> dict[str, list[tuple[int, Reference]]]:
    grouped: dict[str, list[tuple[int, Reference]]] = defaultdict(list)
    for index, ref in enumerate(references):
        grouped[ref.path].append((index, ref))
    return grouped


class _Cache:
    """One PR's judgements on disk, written after each new one."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self.entries: dict[str, Any] = read_json(path) if path.is_file() else {}

    def put(self, key: str, judgement: Judgement) -> None:
        with self._lock:
            self.entries[key] = {
                "matched": judgement.matched,
                "reasons": judgement.reasons,
                "cost_usd": judgement.cost_usd,
                "model": judgement.model,
            }
            write_json(self._path, self.entries)


@dataclass
class PrJudged:
    matches: list[list[int]]
    judge_cost_usd: float
    judge_calls: int
    failures: list[str]


def judge_pr(
    services: Services, pr: BenchPr, generated: list[Generated], cache_path: Path, workers: int
) -> PrJudged:
    """What each generated comment covers, as indices into the PR's references."""
    grouped = references_by_path(pr.references)
    model = services.model("verifier")
    cache = _Cache(cache_path)
    keys: list[str | None] = []
    todo: dict[str, tuple[Generated, list[Reference]]] = {}
    for g in generated:
        refs = [ref for _, ref in grouped.get(g.path, [])]
        if not refs:
            keys.append(None)
            continue
        key = cache_key(model, g.path, g, refs)
        keys.append(key)
        if key not in cache.entries:
            todo[key] = (g, refs)

    failures: list[str] = []

    def work(key: str) -> None:
        g, refs = todo[key]
        try:
            cache.put(key, judge(services, g.path, g, refs))
        except JudgeError as exc:
            failures.append(f"{g.path}: {exc}")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(work, todo))

    matches: list[list[int]] = []
    cost = 0.0
    calls = 0
    for g, cache_id in zip(generated, keys, strict=True):
        entry = cache.entries.get(cache_id) if cache_id else None
        if entry is None:
            matches.append([])
            continue
        calls += 1
        cost += float(entry.get("cost_usd", 0.0))
        indices = [index for index, _ in grouped[g.path]]
        matches.append([indices[number - 1] for number in entry["matched"]])
    return PrJudged(matches, round(cost, 6), calls, failures)


def score_slice(
    services: Services,
    data_dir: Path,
    name: str,
    prs: list[BenchPr],
    say: Log,
    workers: int = 4,
    *,
    include_unanchored: bool = False,
) -> dict[str, Any]:
    """Judge and score every PR of the slice; write results.json and report.md."""
    directory = slice_dir(data_dir, name)
    manifest_path = directory / SLICE_MANIFEST
    if not manifest_path.is_file():
        raise BenchError(f"no slice named {name!r} here; run: uv run assay bench run")
    manifest = read_json(manifest_path)
    by_key = {pr.key: pr for pr in prs}
    overall = Counts()
    languages: dict[str, Counts] = defaultdict(Counts)
    agents: dict[str, Counts] = defaultdict(Counts)
    rows: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []
    for key in manifest["prs"]:
        pr = by_key.get(key)
        path = run_file(data_dir, name, key)
        record = read_json(path) if path.is_file() else None
        if pr is None or record is None or record.get("status") != "done":
            reason = "not run yet" if record is None else str(record.get("error", "failed"))
            missing.append({"key": key, "reason": reason})
            continue
        everything = [Generated.from_json(g) for g in record["generated"]]
        generated = [g for g in everything if include_unanchored or g.anchored]
        unanchored = sum(1 for g in everything if not g.anchored)
        say(f"{pr.url}: judging {len(generated)} comment(s)")
        judged = judge_pr(
            services, pr, generated, directory / "judgements" / f"{key}.json", workers
        )
        if judged.failures:
            missing.append({"key": key, "reason": f"judge failed: {judged.failures[0]}"})
            continue
        expected = len(pr.references)
        score = score_pr(expected, judged.matches)
        overall.add(score.counts)
        languages[pr.language].add(score.counts)
        for agent, counts in by_agent(generated, judged.matches, expected).items():
            agents[agent].add(counts)
        usage = run_usage(services, int(record["run_id"]))
        rows.append(
            {
                "key": key,
                "url": pr.url,
                "language": pr.language,
                "change_lines": pr.change_lines,
                **score.counts.to_json(),
                "unanchored": unanchored,
                "unanchored_excluded": len(everything) - len(generated),
                "review_cost_usd": usage["cost_usd"],
                "review_llm_calls": usage["llm_calls"],
                "model_seconds": usage["model_seconds"],
                "wall_seconds": record.get("wall_seconds"),
                "judge_cost_usd": judged.judge_cost_usd,
                "judge_calls": judged.judge_calls,
            }
        )
    results = {
        "slice": name,
        "spec": manifest["spec"],
        "dataset_version": manifest.get("dataset_version"),
        "dataset_sha256": manifest["dataset_sha256"],
        "judge_model": services.model("verifier"),
        "include_unanchored": include_unanchored,
        "unanchored_excluded": sum(r["unanchored_excluded"] for r in rows),
        "evaluated": len(rows),
        "missing": missing,
        "overall": overall.to_json(),
        "by_language": {k: v.to_json() for k, v in sorted(languages.items())},
        "by_agent": {k: v.to_json() for k, v in sorted(agents.items())},
        "prs": rows,
        "review_cost_usd": round(sum(r["review_cost_usd"] for r in rows), 4),
        "judge_cost_usd": round(sum(r["judge_cost_usd"] for r in rows), 4),
    }
    write_json(directory / RESULTS, results)
    (directory / REPORT).write_bytes(render_report(results).encode("utf-8"))
    return results


def _metric_row(label: str, m: dict[str, Any]) -> str:
    return (
        f"| {label} | {m['precision']:.3f} | {m['recall']:.3f} | {m['f1']:.3f} | "
        f"{m['matched_generated']}/{m['generated']} | {m['covered']}/{m['expected']} |"
    )


_METRIC_HEAD: Final = (
    "| | Precision | Recall | F1 | Useful / generated | Covered / references |\n"
    "|---|---:|---:|---:|---:|---:|"
)


def render_report(results: dict[str, Any]) -> str:
    lines = [
        f"# Benchmark: {results['slice']}",
        "",
        f"AACR-Bench {results['dataset_version']}, {results['evaluated']} PR(s) evaluated, "
        f"{len(results['missing'])} missing. Judge: {results['judge_model']}. "
        f"Review cost ${results['review_cost_usd']:.2f}, judging ${results['judge_cost_usd']:.2f}.",
        "",
        (
            "Unanchored findings are counted."
            if results["include_unanchored"]
            else f"Unanchored findings are left out ({results['unanchored_excluded']} in all)."
        ),
        "",
        _METRIC_HEAD,
        _metric_row("Overall", results["overall"]),
        "",
        "## By language",
        "",
        _METRIC_HEAD,
        *(_metric_row(k, v) for k, v in results["by_language"].items()),
        "",
        "## By agent",
        "",
        "Recall is against all references, so agents with a narrow brief score low on it.",
        "",
        _METRIC_HEAD,
        *(_metric_row(k, v) for k, v in results["by_agent"].items()),
        "",
        "## By PR",
        "",
        "| PR | Language | Lines | P | R | F1 | Unanchored left out | Review $ | Wall s |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        *(
            f"| {r['url']} | {r['language']} | {r['change_lines']} | {r['precision']:.3f} | "
            f"{r['recall']:.3f} | {r['f1']:.3f} | {r['unanchored_excluded']} | "
            f"{r['review_cost_usd']:.2f} | "
            f"{r['wall_seconds'] or 0:.0f} |"
            for r in results["prs"]
        ),
    ]
    if results["missing"]:
        lines += ["", "## Missing", ""]
        lines += [f"- {m['key']}: {m['reason']}" for m in results["missing"]]
    return "\n".join(lines) + "\n"
