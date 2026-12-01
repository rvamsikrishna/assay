"""`assay bench score`: judge the generated comments and compute precision, recall and F1.

Two metrics are reported from the same judgements: file-level (AACR-Bench's evaluator default)
and line-level (the stricter "semantic" score of the AACR-Bench paper, arXiv 2601.19494, and of
work compared with it). Both are described below.

The file-level metric is AACR-Bench's current default, "file-level semantic coverage", adapted from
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

The line-level metric keeps, of the references the judge matched to a generated comment, only
those whose line range overlaps the comment's (both inclusive), then applies the same greedy
deduplication and formulas. It needs no judge call of its own. A missing line on either side
(no line, or 0) means no overlap. Line numbers on the two diff sides count different files, so
a comment on the old side (left) never overlaps a reference on the new side (right), as the
paper's path, side and line filter has it; a comment whose side was not recorded is taken to be
on the new side, where Assay posts a finding without one.

Unanchored findings (the quote the agent gave was not found in the code) are left out by
default: the app demotes them as possibly invented, and a reviewer would not post them.
`include_unanchored` counts them; results.json records the mode and how many were left out.

Per agent, the same sums are taken over the comments that agent raised (a finding several
agents raised counts for each), against all the PR's references.

Judgements are cached in <slice>/judgements/<key>.json by what they depend on (prompt version,
model, texts), so a score interrupted or repeated asks only for what is missing.

Alongside the scores, results.json holds what a number alone hides:
- an interval for each overall number (assay.bench.stats), as a slice this size moves F1 by a few
  hundredths between runs, and `assay bench compare` for the change between two runs;
- the score of only the findings the PR page shows by default ("as shown");
- duplicates: findings that covered only references an earlier finding had covered;
- each half of the slice (tune and test), fixed by PR key;
- each finding's facts and outcome, so a ranking or cut-off can be tried on the cached
  judgements without a new run.
report.md shows the numbers, and unmatched.md lists the findings that matched nothing, for a
person to judge: the references are incomplete, so some of those are real issues.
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
from assay.bench.stats import TOKEN_KINDS, PrCounts, half, intervals
from assay.services import Services

RESULTS: Final = "results.json"
REPORT: Final = "report.md"
UNMATCHED: Final = "unmatched.md"
# How many unmatched findings unmatched.md lists, picked evenly across the slice.
UNMATCHED_LISTED: Final = 40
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


def lines_overlap(generated: Generated, reference: Reference) -> bool:
    """Whether a generated comment's line range overlaps a reference's, on the same diff side."""
    if (generated.side or "right") != reference.side:
        return False
    start = generated.start_line
    end = generated.end_line or start
    if not start or not end or start < 1 or reference.start_line < 1:
        return False
    low, high = sorted((start, end))
    # The dataset's ranges are already in order (dataset.group_prs).
    return low <= reference.end_line and reference.start_line <= high


def line_matches(
    generated: Sequence[Generated],
    matches: Sequence[Sequence[int]],
    references: Sequence[Reference],
) -> list[list[int]]:
    """Of the references each generated comment covers, those whose lines it overlaps."""
    return [
        [index for index in matched if lines_overlap(g, references[index])]
        for g, matched in zip(generated, matches, strict=True)
    ]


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


def _by_name(totals: dict[str, Counts]) -> dict[str, Any]:
    return {k: v.to_json() for k, v in sorted(totals.items())}


@dataclass
class _Totals:
    """One metric's sums over the slice: overall, as shown, and by half, language and agent."""

    overall: Counts = field(default_factory=Counts)
    shown: Counts = field(default_factory=Counts)
    halves: dict[str, Counts] = field(default_factory=lambda: defaultdict(Counts))
    languages: dict[str, Counts] = field(default_factory=lambda: defaultdict(Counts))
    agents: dict[str, Counts] = field(default_factory=lambda: defaultdict(Counts))

    def add(
        self, pr: BenchPr, generated: Sequence[Generated], matches: Sequence[Sequence[int]]
    ) -> tuple[PrScore, PrScore]:
        """Add one PR; its score, and the score of only what the PR page shows."""
        expected = len(pr.references)
        score = score_pr(expected, matches)
        shown = score_pr(expected, [m for g, m in zip(generated, matches, strict=True) if g.shown])
        self.overall.add(score.counts)
        self.shown.add(shown.counts)
        self.halves[half(pr.key)].add(score.counts)
        self.languages[pr.language].add(score.counts)
        for agent, counts in by_agent(generated, matches, expected).items():
            self.agents[agent].add(counts)
        return score, shown

    def to_json(
        self, suffix: str, rows: Sequence[dict[str, Any]], shown_rows: Sequence[dict[str, Any]]
    ) -> dict[str, Any]:
        """The results.json keys, each name ending in `suffix`; `rows` are the PRs' counts."""
        return {
            f"overall{suffix}": self.overall.to_json(),
            f"overall{suffix}_interval": intervals([PrCounts.from_json(r) for r in rows]),
            f"shown{suffix}": self.shown.to_json(),
            f"shown{suffix}_interval": intervals([PrCounts.from_json(r) for r in shown_rows]),
            f"by_half{suffix}": _by_name(self.halves),
            f"by_language{suffix}": _by_name(self.languages),
            f"by_agent{suffix}": _by_name(self.agents),
        }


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
    file_level, line_level = _Totals(), _Totals()
    duplicates = 0
    unmatched: list[dict[str, Any]] = []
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
        line_m = line_matches(generated, judged.matches, pr.references)
        score, shown_score = file_level.add(pr, generated, judged.matches)
        line_score, shown_line_score = line_level.add(pr, generated, line_m)
        referenced = references_by_path(pr.references)
        findings = [
            {
                **finding_record(g, matched, new, bool(referenced.get(g.path))),
                "covered_line": bool(on_lines),
                "hit_new_line": new_on_lines,
            }
            for g, matched, new, on_lines, new_on_lines in zip(
                generated, judged.matches, score.hit_new, line_m, line_score.hit_new, strict=True
            )
        ]
        pr_duplicates = sum(1 for f in findings if f["duplicate"])
        duplicates += pr_duplicates
        unmatched += [
            {"url": pr.url, **f, "text": g.text}
            for g, f in zip(generated, findings, strict=True)
            if not f["covered"]
        ]
        usage = run_usage(services, int(record["run_id"]))
        rows.append(
            {
                "key": key,
                "url": pr.url,
                "language": pr.language,
                "change_lines": pr.change_lines,
                **score.counts.to_json(),
                "line": line_score.counts.to_json(),
                "unanchored": unanchored,
                "unanchored_excluded": len(everything) - len(generated),
                "review_cost_usd": usage["cost_usd"],
                "review_llm_calls": usage["llm_calls"],
                "review_tokens": usage["tokens"],
                "model_seconds": usage["model_seconds"],
                "wall_seconds": record.get("wall_seconds"),
                "judge_cost_usd": judged.judge_cost_usd,
                "judge_calls": judged.judge_calls,
                "half": half(key),
                "duplicates": pr_duplicates,
                "shown": shown_score.counts.to_json(),
                "shown_line": shown_line_score.counts.to_json(),
                "findings": findings,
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
        **file_level.to_json("", rows, [r["shown"] for r in rows]),
        **line_level.to_json("_line", [r["line"] for r in rows], [r["shown_line"] for r in rows]),
        "duplicates": duplicates,
        "prs": rows,
        "review_cost_usd": round(sum(r["review_cost_usd"] for r in rows), 4),
        "review_tokens": {
            kind: sum(r["review_tokens"][kind] for r in rows) for kind in TOKEN_KINDS
        },
        "judge_cost_usd": round(sum(r["judge_cost_usd"] for r in rows), 4),
    }
    write_json(directory / RESULTS, results)
    (directory / REPORT).write_bytes(render_report(results).encode("utf-8"))
    (directory / UNMATCHED).write_bytes(render_unmatched(name, unmatched).encode("utf-8"))
    return results


def finding_record(
    generated: Generated, matched: Sequence[int], hit_new: bool, has_references: bool
) -> dict[str, Any]:
    """One finding's facts and outcome, for trying a ranking or cut-off on cached judgements."""
    return {
        "path": generated.path,
        "lines": generated.lines,
        "severity": generated.severity,
        "confidence": generated.confidence,
        "verification": generated.verification,
        "has_fix": generated.has_fix,
        "agents": list(generated.agents),
        "shown": generated.shown,
        "has_references": has_references,
        "covered": bool(matched),
        "hit_new": hit_new,
        # It matched, but only references an earlier finding had already covered.
        "duplicate": bool(matched) and not hit_new,
    }


def render_unmatched(name: str, unmatched: Sequence[dict[str, Any]]) -> str:
    """Findings that matched no reference, for a person to judge whether each is a real issue.

    Picked evenly across the slice in generation order, so every PR is represented.
    """
    step = max(1, len(unmatched) / UNMATCHED_LISTED) if unmatched else 1
    picked = [unmatched[int(i * step)] for i in range(min(UNMATCHED_LISTED, len(unmatched)))]
    lines = [
        f"# Unmatched findings: {name}",
        "",
        f"{len(unmatched)} finding(s) matched no reference; {len(picked)} are listed. The "
        "references are incomplete, so mark each one: a real issue, not worth raising, or wrong. "
        "The share of real issues estimates how much the strict precision understates.",
        "",
    ]
    for number, f in enumerate(picked, 1):
        where = f"{f['path']}:{f['lines']}" if f["lines"] else f["path"]
        no_refs = "" if f["has_references"] else " (no references on this file)"
        lines += [
            f"## {number}. {where}{no_refs}",
            "",
            f"{f['url']} · {f['severity']} · {f['confidence'] or 'no confidence'} · "
            f"verifier: {f['verification'] or 'not checked'} · {', '.join(f['agents'])}",
            "",
            *(f"> {line}" if line else ">" for line in f["text"].splitlines()),
            "",
            "Verdict: [ ] real issue  [ ] not worth raising  [ ] wrong",
            "",
        ]
    return "\n".join(lines) + "\n"


def _metric_row(label: str, m: dict[str, Any]) -> str:
    return (
        f"| {label} | {m['precision']:.3f} | {m['recall']:.3f} | {m['f1']:.3f} | "
        f"{m['matched_generated']}/{m['generated']} | {m['covered']}/{m['expected']} |"
    )


_METRIC_HEAD: Final = (
    "| | Precision | Recall | F1 | Useful / generated | Covered / references |\n"
    "|---|---:|---:|---:|---:|---:|"
)


def _interval_row(label: str, m: dict[str, Any], ci: dict[str, list[float]] | None) -> str:
    if not ci:
        return _metric_row(label, m)
    return (
        f"| {label} | {m['precision']:.3f} ({ci['precision'][0]:.3f}-{ci['precision'][1]:.3f}) | "
        f"{m['recall']:.3f} ({ci['recall'][0]:.3f}-{ci['recall'][1]:.3f}) | "
        f"{m['f1']:.3f} ({ci['f1'][0]:.3f}-{ci['f1'][1]:.3f}) | "
        f"{m['matched_generated']}/{m['generated']} | {m['covered']}/{m['expected']} |"
    )


def _both(results: dict[str, Any], key: str) -> list[str]:
    """A breakdown's rows, file-level then line-level, each name marked with its metric."""
    return [
        *(_metric_row(f"{k}, file-level", v) for k, v in results[key].items()),
        *(_metric_row(f"{k}, line-level", v) for k, v in results[f"{key}_line"].items()),
    ]


def render_report(results: dict[str, Any]) -> str:
    generated = results["overall"]["generated"]
    duplicates = results["duplicates"]
    tokens = results["review_tokens"]
    lines = [
        f"# Benchmark: {results['slice']}",
        "",
        f"AACR-Bench {results['dataset_version']}, {results['evaluated']} PR(s) evaluated, "
        f"{len(results['missing'])} missing. Judge: {results['judge_model']}. "
        f"Review cost ${results['review_cost_usd']:.2f}, judging ${results['judge_cost_usd']:.2f}. "
        f"Review tokens: {tokens['input']:,} input, {tokens['cache_write']:,} cache write, "
        f"{tokens['cache_read']:,} cache read, {tokens['output']:,} output.",
        "",
        (
            "Unanchored findings are counted."
            if results["include_unanchored"]
            else f"Unanchored findings are left out ({results['unanchored_excluded']} in all)."
        ),
        "",
        "File-level: a finding matches a reference the judge found equivalent anywhere in the "
        "same file (AACR-Bench's evaluator default). Line-level: it must also overlap the "
        "reference's lines on the same diff side (the AACR-Bench paper's score), so its recall "
        "is never higher.",
        "",
        "In brackets: the 95% interval over the slice's PRs. Two runs whose intervals overlap "
        "may not differ at all; use `assay bench compare` for the change between them.",
        "",
        _METRIC_HEAD,
        _interval_row("Overall, file-level", results["overall"], results["overall_interval"]),
        _interval_row(
            "Overall, line-level", results["overall_line"], results["overall_line_interval"]
        ),
        _interval_row("As shown, file-level", results["shown"], results["shown_interval"]),
        _interval_row(
            "As shown, line-level", results["shown_line"], results["shown_line_interval"]
        ),
        "",
        "As shown: only the findings the PR page shows by default (not speculative, not below "
        f"the strictness). Duplicates: {duplicates} of {generated} finding(s) covered only "
        "references an earlier finding had covered (file-level); they count against precision.",
        "",
        "## By half",
        "",
        "Tune on one half and report on the other: a gain found and measured on the same PRs "
        "is partly luck.",
        "",
        _METRIC_HEAD,
        *_both(results, "by_half"),
        "",
        "## By language",
        "",
        _METRIC_HEAD,
        *_both(results, "by_language"),
        "",
        "## By agent",
        "",
        "Recall is against all references, so agents with a narrow brief score low on it.",
        "",
        _METRIC_HEAD,
        *_both(results, "by_agent"),
        "",
        "## By PR",
        "",
        "| PR | Language | Lines | P | R | F1 | Line-level F1 | Unanchored left out | "
        "Review $ | Wall s |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        *(
            f"| {r['url']} | {r['language']} | {r['change_lines']} | {r['precision']:.3f} | "
            f"{r['recall']:.3f} | {r['f1']:.3f} | {r['line']['f1']:.3f} | "
            f"{r['unanchored_excluded']} | {r['review_cost_usd']:.2f} | "
            f"{r['wall_seconds'] or 0:.0f} |"
            for r in results["prs"]
        ),
    ]
    if results["missing"]:
        lines += ["", "## Missing", ""]
        lines += [f"- {m['key']}: {m['reason']}" for m in results["missing"]]
    return "\n".join(lines) + "\n"
