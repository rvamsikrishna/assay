"""The benchmark: dataset, slices, scoring, the judge, the scratch-folder guard and a full run."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest

from assay import cli, secrets
from assay.app_settings import model_source, save_model_source
from assay.bench import dataset, guard, runner, scoring, stats, trials
from assay.bench.dataset import BenchPr, Reference
from assay.bench.guard import BenchError
from assay.bench.judge import Generated, build_prompt, parse_matched
from assay.bench.slicing import (
    SliceSpec,
    parse_languages,
    repo_sizes,
    select,
    unknown_size_skipped,
)
from assay.config import Settings
from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    Job,
    JobStatus,
    LlmCall,
    PrSnapshot,
    PrThread,
    PullRequest,
    RunStatus,
)
from assay.git.mirror import MirrorError
from assay.github.rest import GitHubRest
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis, run_pin
from assay.secrets import SecretKind, SecretRef
from tests.conftest import READ_TOKEN
from tests.harness import Harness, Scenario
from tests.llm_fake import Reply

FIXTURE = Path(__file__).parent / "fixtures" / "aacr_bench_tiny.json"
SHA_A, SHA_B = "a" * 40, "b" * 40
SHOP = "acme__shop__1"


def fixture_bytes(base: str = SHA_A, head: str = SHA_B) -> bytes:
    return FIXTURE.read_bytes().replace(b"{BASE}", base.encode()).replace(b"{HEAD}", head.encode())


def install(monkeypatch: pytest.MonkeyPatch, data_dir: Path, content: bytes) -> dict[str, Any]:
    """Fetch the fixture as if it were the pinned dataset."""
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setitem(dataset.VERSIONS, "v2", ("data/v2/dataset.json", digest))
    return dataset.fetch(data_dir, "v2", fetcher=lambda _url: content)


def prs_of(content: bytes) -> list[BenchPr]:
    return dataset.group_prs(dataset.parse_rows(json.loads(content)))


def bench_pr(url: str, language: str, lines: int) -> BenchPr:
    ref = parse_pr_ref(url)
    return BenchPr(url, ref, SHA_A, SHA_B, language, lines, [ref_at("a.py", "x")])


def ref_at(path: str, text: str, start: int = 1, end: int = 1) -> Reference:
    return Reference(path, start, end, "right", text, "Code Defect", "Diff Level")


# --- the dataset ----------------------------------------------------------------------------


class TestDataset:
    def test_groups_correct_comments_by_pr(self) -> None:
        prs = prs_of(fixture_bytes())
        assert [pr.key for pr in prs] == [SHOP, "acme__big__3", "acme__web__4"]
        shop = prs[0]
        assert (shop.base_sha, shop.head_sha) == (SHA_A, SHA_B)
        assert shop.language == "Python"
        assert shop.repo == "acme/shop"
        # The label 0 comment is not a reference; the ./ prefix is dropped.
        assert len(shop.references) == 4
        assert shop.references[3].path == "config.py"
        assert all("incorrect" not in ref.text for ref in shop.references)
        # A reversed range is put the right way round.
        web = prs[2]
        assert (web.references[0].start_line, web.references[0].end_line) == (4, 7)

    def test_rejects_bad_rows(self) -> None:
        rows = json.loads(fixture_bytes())
        rows[1]["pr_source_commit"] = "abc"
        with pytest.raises(BenchError, match=r"row 1: pr_source_commit"):
            dataset.parse_rows(rows)
        with pytest.raises(BenchError, match="not a JSON array"):
            dataset.parse_rows({"rows": []})
        rows = json.loads(fixture_bytes())
        rows[2]["pr_url"] = "https://example.com/acme/shop/pull/1"
        with pytest.raises(BenchError, match="row 2: pr_url"):
            dataset.parse_rows(rows)

    def test_one_commit_pair_per_pr(self) -> None:
        rows = json.loads(fixture_bytes())
        rows[1]["pr_target_commit"] = "c" * 40
        with pytest.raises(BenchError, match="two different commit pairs"):
            dataset.group_prs(dataset.parse_rows(rows))

    def test_normalise_path(self) -> None:
        assert dataset.normalise_path(".\\src\\a.py") == "src/a.py"
        assert dataset.normalise_path("/./src/a.py ") == "src/a.py"
        assert dataset.normalise_path("src\\/a.py") == "src/a.py"

    def test_fetch_checks_the_pinned_digest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        content = fixture_bytes()
        urls: list[str] = []

        def fetcher(url: str) -> bytes:
            urls.append(url)
            return content

        with pytest.raises(BenchError, match="does not match the pinned copy"):
            dataset.fetch(tmp_path, "v2", fetcher=fetcher)
        assert urls == [dataset.download_url("v2")]
        assert dataset.REVISION in urls[0]
        assert not (tmp_path / "bench" / dataset.MANIFEST).exists()
        with pytest.raises(BenchError, match="unknown dataset version"):
            dataset.fetch(tmp_path, "v9", fetcher=lambda _url: content)

        manifest = install(monkeypatch, tmp_path, content)
        assert manifest["prs"] == 3
        assert manifest["references"] == 6
        assert manifest["comments"] == 8
        assert manifest["revision"] == dataset.REVISION
        loaded, prs = dataset.load(tmp_path)
        assert loaded == manifest
        assert len(prs) == 3

    def test_fetch_refuses_text_that_is_not_json(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(BenchError, match="not JSON"):
            install(monkeypatch, tmp_path, b"not json")

    def test_load_needs_an_unchanged_fetch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(BenchError, match="no dataset here yet"):
            dataset.load(tmp_path)
        install(monkeypatch, tmp_path, fixture_bytes())
        dataset.dataset_path(tmp_path, "v2").write_bytes(b"[]")
        with pytest.raises(BenchError, match="changed since it was fetched"):
            dataset.load(tmp_path)


# --- slices ---------------------------------------------------------------------------------


class TestSlices:
    prs: ClassVar[list[BenchPr]] = [
        bench_pr("https://github.com/a/py1/pull/1", "Python", 50),
        bench_pr("https://github.com/a/py2/pull/2", "Python", 10),
        bench_pr("https://github.com/a/py2/pull/3", "Python", 10),
        bench_pr("https://github.com/a/huge/pull/4", "Python", 5),
        bench_pr("https://github.com/a/go1/pull/5", "Go", 30),
        bench_pr("https://github.com/a/go2/pull/6", "Go", 30),
        bench_pr("https://github.com/a/cpp/pull/7", "C++", 1),
        bench_pr("https://github.com/a/ts/pull/8", "TypeScript", 900),
    ]
    sizes: ClassVar[dict[str, int | None]] = {
        "a/py1": 100,
        "a/py2": 2000,
        "a/huge": 900_000,
        "a/go1": None,
        "a/go2": 10,
        "a/ts": 1,
    }

    def numbers(self, chosen: list[BenchPr]) -> list[int]:
        return [pr.ref.number for pr in chosen]

    def test_round_robin_smallest_first(self) -> None:
        spec = SliceSpec("s", languages=("python", "go"), max_prs=5, max_repo_mb=500)
        # huge is over 500 MB; go1's size is unknown, so it is left out.
        assert self.numbers(select(self.prs, spec, self.sizes)) == [2, 6, 3, 1]
        assert unknown_size_skipped(spec, self.sizes) == ["a/go1"]
        allowed = SliceSpec("s", ("python", "go"), max_prs=5, allow_unknown_size=True)
        # Allowed, it comes after go2 of equal size.
        assert self.numbers(select(self.prs, allowed, self.sizes)) == [2, 6, 3, 5, 1]
        assert unknown_size_skipped(allowed, self.sizes) == []
        assert unknown_size_skipped(SliceSpec("s", max_repo_mb=None), self.sizes) == []

    def test_the_same_whatever_the_dataset_order(self) -> None:
        spec = SliceSpec("s", languages=("go", "python", "typescript"), max_prs=4)
        shuffled = [*self.prs[5:], *reversed(self.prs[:5])]
        first = select(self.prs, spec, self.sizes)
        assert self.numbers(first) == self.numbers(select(shuffled, spec, self.sizes))
        assert self.numbers(first) == [6, 2, 8, 3]

    def test_limits(self) -> None:
        no_size_limit = SliceSpec("s", languages=("python",), max_prs=9, max_repo_mb=None)
        assert self.numbers(select(self.prs, no_size_limit, self.sizes))[0] == 4
        under = SliceSpec("s", languages=("python", "typescript"), max_prs=9, max_lines=20)
        assert self.numbers(select(self.prs, under, self.sizes)) == [2, 3]

    def test_sizes_are_looked_up_only_for_candidates(self) -> None:
        asked: list[str] = []

        def lookup(repo: str) -> int | None:
            asked.append(repo)
            return 1

        spec = SliceSpec("s", languages=("go",))
        assert repo_sizes(self.prs, spec, lookup) == {"a/go1": 1, "a/go2": 1}
        assert asked == ["a/go1", "a/go2"]
        assert repo_sizes(self.prs, SliceSpec("s", max_repo_mb=None), lookup) == {}

    def test_spec_checks(self) -> None:
        assert parse_languages(" Python, typescript,,python ,GO") == ("python", "typescript", "go")
        with pytest.raises(BenchError, match="slice names"):
            SliceSpec("../etc")
        with pytest.raises(BenchError, match="at least 1"):
            SliceSpec("s", max_prs=0)
        with pytest.raises(BenchError, match="at least one language"):
            SliceSpec("s", languages=())
        assert SliceSpec("s").to_json()["languages"] == ["python", "typescript", "go", "java"]


# --- scoring --------------------------------------------------------------------------------


class TestScoring:
    def test_greedy_dedup_and_one_to_many(self) -> None:
        # g1 covers two references at once; g2 only repeats one; g3 covers nothing.
        score = scoring.score_pr(4, [[0], [0, 1], [1], [], [2]])
        assert score.hit_new == [True, True, False, False, True]
        counts = score.counts
        assert (counts.expected, counts.generated, counts.covered) == (4, 5, 3)
        assert counts.matched_generated == 3
        assert counts.precision == pytest.approx(0.6)
        assert counts.recall == pytest.approx(0.75)
        assert counts.f1 == pytest.approx(2 * 0.6 * 0.75 / 1.35)
        assert counts.to_json()["f1"] == 0.667

    def test_generation_order_decides_duplicates(self) -> None:
        # The broad comment first makes the narrow one a duplicate.
        assert scoring.score_pr(2, [[0, 1], [0]]).counts.matched_generated == 1
        assert scoring.score_pr(2, [[0], [0, 1]]).counts.matched_generated == 2

    def test_nothing_generated_or_expected(self) -> None:
        counts = scoring.score_pr(0, []).counts
        assert (counts.precision, counts.recall, counts.f1) == (0.0, 0.0, 0.0)
        total = scoring.Counts()
        total.add(scoring.score_pr(2, [[0]]).counts)
        total.add(scoring.score_pr(3, [[], [1, 2]]).counts)
        assert total.to_json() == {
            "expected": 5,
            "generated": 3,
            "covered": 3,
            "matched_generated": 2,
            "precision": 0.667,
            "recall": 0.6,
            "f1": 0.632,
        }

    def test_by_agent(self) -> None:
        generated = [
            Generated("a.py", 1, 1, "x", ("security", "correctness")),
            Generated("a.py", 2, 2, "y", ("correctness",)),
            Generated("b.py", 3, 3, "z", ("design",)),
        ]
        agents = scoring.by_agent(generated, [[0], [0], [1]], 4)
        assert sorted(agents) == ["correctness", "design", "security"]
        assert agents["correctness"].matched_generated == 1
        assert agents["correctness"].generated == 2
        assert agents["security"].covered == 1
        assert agents["design"].expected == 4

    def test_lines_overlap(self) -> None:
        ref = ref_at("a.py", "r", 10, 12)

        def at(start: int | None, end: int | None, side: str = "right") -> bool:
            return scoring.lines_overlap(Generated("a.py", start, end, "g", side=side), ref)

        # Both ranges are inclusive.
        assert at(12, 14)
        assert at(8, 10)
        assert at(11, 11)
        assert at(1, 40)
        assert not at(13, 20)
        assert not at(5, 9)
        # A reversed range, a missing end, a missing or 0 line.
        assert at(14, 11)
        assert at(10, None)
        assert not at(None, None)
        assert not at(0, 0)
        # The other diff side never overlaps; an unrecorded side is the new (right) side.
        assert not at(10, 12, "left")
        assert at(10, 12, "")
        left = Reference("a.py", 10, 12, "left", "r", "Code Defect", "Diff Level")
        assert scoring.lines_overlap(Generated("a.py", 10, 10, "g", side="left"), left)
        assert not scoring.lines_overlap(Generated("a.py", 10, 10, "g"), left)
        assert not scoring.lines_overlap(Generated("a.py", 1, 1, "g"), ref_at("a.py", "r", 0, 0))

    def test_line_level_keeps_only_matches_on_the_lines(self) -> None:
        refs = [ref_at("a.py", "one", 1, 2), ref_at("a.py", "two", 20, 20)]
        generated = [
            Generated("a.py", 2, 2, "near one"),
            Generated("a.py", 5, 5, "between"),
            Generated("a.py", 20, 21, "on two"),
        ]
        file_matches = [[0, 1], [0], [1]]
        line_m = scoring.line_matches(generated, file_matches, refs)
        assert line_m == [[0], [], [1]]
        # The same dedup on what is left: recall never rises, but precision can, as a comment
        # that only repeated a broader one at file level may be the first on its lines.
        file_level = scoring.score_pr(2, file_matches)
        line_level = scoring.score_pr(2, line_m)
        assert file_level.hit_new == [True, False, False]
        assert line_level.hit_new == [True, False, True]
        assert (file_level.counts.matched_generated, line_level.counts.matched_generated) == (1, 2)
        assert (file_level.counts.covered, line_level.counts.covered) == (2, 2)


# --- the judge ------------------------------------------------------------------------------


class TestJudge:
    def test_parse_matched(self) -> None:
        assert parse_matched({"matched": [3, 1, 1, 9, 0, True, "2"], "verdicts": []}, 3) == [1, 3]
        verdicts = [
            {"number": 2, "match": True, "reason": ""},
            {"number": 1, "match": False, "reason": ""},
            {"number": 5, "match": True, "reason": ""},
            "junk",
        ]
        assert parse_matched({"verdicts": verdicts}, 3) == [2]
        assert parse_matched({"verdicts": "junk"}, 3) == []
        assert parse_matched(None, 3) == []

    def test_prompt(self) -> None:
        refs = [ref_at("a.py", "First concern", 3, 5), ref_at("a.py", "Second", 0, 0)]
        prompt = build_prompt("a.py", Generated("a.py", None, None, "Mine {x}"), refs)
        assert "(all from the same file: a.py)" in prompt
        assert "[L?] Mine {x}" in prompt
        assert "1. [L3-5] First concern\n2. [L?] Second" in prompt

    def test_generated_round_trip(self) -> None:
        g = Generated("a.py", 1, 2, "text", ("security",), "high")
        assert Generated.from_json(g.to_json()) == g
        full = Generated(
            "a.py",
            1,
            2,
            "text",
            ("security",),
            "high",
            confidence="likely",
            verification="confirmed",
            has_fix=True,
            shown=False,
        )
        assert Generated.from_json(full.to_json()) == full
        left = Generated("a.py", 1, 2, "text", side="left")
        assert Generated.from_json(left.to_json()).side == "left"

    def test_runs_recorded_before_the_extra_facts_still_load(self) -> None:
        old = {"path": "a.py", "start_line": 1, "end_line": 1, "text": "t"}
        g = Generated.from_json(old)
        assert (g.confidence, g.verification, g.has_fix, g.shown) == ("", "", False, True)
        assert g.side == ""


class TestStats:
    @staticmethod
    def _rows(*counts: tuple[int, int, int, int]) -> list[stats.PrCounts]:
        return [stats.PrCounts(*c) for c in counts]

    def test_metrics_sum_counts_across_prs(self) -> None:
        m = stats.metrics(self._rows((4, 2, 2, 1), (6, 8, 3, 3)))
        assert m["precision"] == pytest.approx(4 / 10)
        assert m["recall"] == pytest.approx(5 / 10)
        assert m["f1"] == pytest.approx(2 * 0.4 * 0.5 / 0.9)

    def test_intervals_hold_the_number_and_repeat(self) -> None:
        rows = self._rows(*[(4, 3, 1 + i % 3, i % 3) for i in range(20)])
        ci = stats.intervals(rows, resamples=300)
        value = stats.metrics(rows)
        for name in ("precision", "recall", "f1"):
            low, high = ci[name]
            assert low <= value[name] <= high
            assert low < high
        assert stats.intervals(rows, resamples=300) == ci

    def test_one_identical_pr_has_no_spread(self) -> None:
        ci = stats.intervals(self._rows((2, 2, 1, 1)), resamples=50)
        assert ci["precision"] == [0.5, 0.5]
        assert stats.intervals([]) == {n: [0.0, 0.0] for n in ("precision", "recall", "f1")}

    def test_compare_pairs_prs_and_sees_a_clear_gain(self) -> None:
        before = {f"pr{i}": stats.PrCounts(4, 4, 1, 1) for i in range(30)}
        after = {f"pr{i}": stats.PrCounts(4, 2, 2, 2) for i in range(30)}
        after["extra"] = stats.PrCounts(1, 1, 1, 1)
        result = stats.compare(before, after, resamples=200)
        assert result["prs"] == 30
        assert result["only_after"] == ["extra"]
        f1 = result["metrics"]["f1"]
        assert f1["change"] > 0
        assert f1["interval"][0] > 0
        assert f1["better"] == 1.0
        text = stats.render_comparison(result)
        assert "f1" in text
        assert ": better" in text
        assert "after only: extra" in text

    def test_compare_of_a_run_with_itself_shows_no_change(self) -> None:
        runs = {f"pr{i}": stats.PrCounts(4, 3, i % 4, i % 3) for i in range(12)}
        result = stats.compare(runs, runs, resamples=100)
        assert result["metrics"]["f1"]["interval"] == [0.0, 0.0]
        assert "no clear change" in stats.render_comparison(result)
        assert stats.compare(runs, {}, resamples=10)["metrics"] == {}

    def test_counts_are_averaged_over_repeated_runs(self) -> None:
        mean = stats.PrCounts.mean([stats.PrCounts(4, 3, 1, 1), stats.PrCounts(4, 5, 2, 2)])
        assert mean == stats.PrCounts(4.0, 4.0, 1.5, 1.5)

    def test_halves_are_fixed_by_key_and_both_used(self) -> None:
        keys = [f"owner/repo#{n}" for n in range(40)]
        halves = [stats.half(k) for k in keys]
        assert set(halves) == {"tune", "test"}
        assert [stats.half(k) for k in keys] == halves

    def test_finding_record_marks_duplicates(self) -> None:
        g = Generated("a.py", 3, 4, "t", ("security",), "high", verification="confirmed")
        first = scoring.finding_record(g, [0], True, True)
        again = scoring.finding_record(g, [0], False, True)
        missed = scoring.finding_record(g, [], False, False)
        assert (first["covered"], first["duplicate"]) == (True, False)
        assert (again["covered"], again["duplicate"]) == (True, True)
        assert (missed["covered"], missed["duplicate"], missed["has_references"]) == (
            False,
            False,
            False,
        )
        assert first["lines"] == "3-4"
        assert first["verification"] == "confirmed"

    def test_unmatched_lists_at_most_the_limit_spread_over_the_slice(self) -> None:
        rows = [
            {
                "url": f"https://x/{i}",
                "path": "a.py",
                "lines": "",
                "severity": "low",
                "confidence": "",
                "verification": "",
                "agents": ["testing"],
                "has_references": i % 2 == 0,
                "text": f"finding {i}\n\nmore",
            }
            for i in range(100)
        ]
        text = scoring.render_unmatched("tiny", rows)
        assert "100 finding(s) matched no reference; 40 are listed" in text
        assert text.count("Verdict: [ ] real issue") == 40
        assert "https://x/0 " in text
        assert "https://x/97 " in text
        assert "(no references on this file)" in text
        assert "> finding 0\n>\n> more" in text
        empty = scoring.render_unmatched("t", [])
        assert "0 finding(s) matched no reference; 0 are listed" in empty


# --- repeated runs and their comparison -----------------------------------------------------


def counts_row(expected: int, generated: int, covered: int, matched: int) -> dict[str, int]:
    return {
        "expected": expected,
        "generated": generated,
        "covered": covered,
        "matched_generated": matched,
    }


def scored_pr(
    key: str,
    file_level: tuple[int, int, int, int],
    line_level: tuple[int, int, int, int] | None = None,
    cost: float = 1.0,
    tokens: int | None = 100,
) -> dict[str, Any]:
    """A PR row of results.json as scoring writes it; None leaves a field out, as older files."""
    row: dict[str, Any] = {"key": key, **counts_row(*file_level), "review_cost_usd": cost}
    if line_level is not None:
        row["line"] = counts_row(*line_level)
    if tokens is not None:
        row["review_tokens"] = {
            "input": tokens,
            "cache_write": tokens * 2,
            "cache_read": tokens * 10,
            "output": tokens // 2,
        }
    return row


def results_of(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"prs": list(rows)}


class TestTrials:
    def test_two_arms_of_trials_are_averaged_and_paired(self) -> None:
        keys = [f"pr{i}" for i in range(20)]
        before = [
            results_of(*(scored_pr(k, (4, 4, 1, 1), (4, 4, 1, 1), 1.0, 100) for k in keys)),
            results_of(
                *(scored_pr(k, (4, 4, 2, 2), (4, 4, 1, 1), 3.0, 300) for k in keys),
                scored_pr("extra", (1, 1, 1, 1), (1, 1, 1, 1)),
            ),
        ]
        after = [
            results_of(*(scored_pr(k, (4, 2, 2, 2), (4, 2, 2, 2), 3.0, 300) for k in keys)),
            results_of(*(scored_pr(k, (4, 2, 3, 2), (4, 2, 2, 2), 3.0, 300) for k in keys)),
        ]
        result = trials.compare_arms(before, after, resamples=200)
        assert result["trials"] == {"before": 2, "after": 2}
        assert result["prs"] == 20
        assert result["left_out"] == ["extra"]
        assert result["unavailable"] == []
        file_level = result["metrics"]["file"]
        # Before: each PR averages to 4 references, 4 generated, 1.5 covered and matched.
        assert file_level["before"]["precision"] == 0.375
        assert file_level["before"]["recall"] == 0.375
        assert file_level["before"]["trials_f1"] == [0.25, 0.5]
        assert file_level["after"]["recall"] == 0.625
        low, high = file_level["before"]["interval"]["f1"]
        assert low <= file_level["before"]["f1"] <= high
        paired = file_level["paired"]["f1"]
        assert paired["change"] > 0
        assert paired["interval"][0] > 0
        expected_pct = (file_level["after"]["f1"] / file_level["before"]["f1"] - 1) * 100
        assert paired["change_pct"] == pytest.approx(expected_pct, abs=0.2)
        line_level = result["metrics"]["line"]
        assert line_level["before"]["recall"] == 0.25
        assert line_level["after"]["recall"] == 0.5
        usage = result["usage"]
        assert usage["before"]["cost_usd"] == 40.0
        assert usage["before"]["cost_per_pr_usd"] == 2.0
        assert usage["after"]["cost_usd"] == 60.0
        assert usage["change_pct"]["cost_usd"] == 50.0
        assert usage["before"]["findings_per_pr"] == 4.0
        assert usage["change_pct"]["findings_per_pr"] == -50.0
        assert usage["before"]["tokens"]["input"] == 4000
        assert usage["before"]["tokens_per_pr"]["cache_read"] == 2000
        assert usage["before"]["tokens"]["total"] == 4000 + 8000 + 40000 + 2000
        assert usage["change_pct"]["tokens"]["output"] == 50.0

        text = trials.render_text(result)
        assert "Before: 2 trial(s); after: 2 trial(s). 20 PR(s)" in text
        assert "Left out, not scored in every trial: extra" in text
        assert "File-level:" in text
        assert "Line-level:" in text
        assert ": better" in text
        assert "each trial's F1: before 0.250, 0.500" in text
        assert "Review cost: $40.00 -> $60.00 in all (+50.0%)" in text
        assert "cache read 2,000 -> 3,000 (+50.0%)" in text
        markdown = trials.render_markdown(result, {"before": ["b1", "b2"], "after": ["a1", "a2"]})
        assert markdown.startswith("# Benchmark comparison")
        assert "- Before, 2 trial(s): b1, b2" in markdown
        assert "## Line-level" in markdown
        assert "| F1 |" in markdown
        assert "| Review cost, all PRs | $40.00 | $60.00 | +50.0% |" in markdown
        assert "| Cache write tokens per PR | 400 | 600 | +50.0% |" in markdown

    def test_one_run_per_arm_compared_with_itself(self) -> None:
        run = results_of(*(scored_pr(f"pr{i}", (4, 3, i % 4, i % 3)) for i in range(12)))
        result = trials.compare_arms([run], [run], resamples=50)
        assert result["metrics"]["file"]["paired"]["f1"]["interval"] == [0.0, 0.0]
        assert result["metrics"]["file"]["paired"]["f1"]["change_pct"] == 0.0
        assert "no clear change" in trials.render_text(result)

    def test_older_results_lack_the_line_level_and_tokens(self) -> None:
        old = results_of(scored_pr("pr1", (2, 2, 1, 1), tokens=None))
        new = results_of(scored_pr("pr1", (2, 2, 1, 1), (2, 2, 0, 0), cost=0.0))
        result = trials.compare_arms([old], [new], resamples=10)
        assert list(result["metrics"]) == ["file"]
        assert result["unavailable"] == ["line-level", "tokens"]
        assert result["usage"]["before"]["tokens"] is None
        assert "tokens" not in result["usage"]["change_pct"]
        text = trials.render_text(result)
        assert "Not in every results file: line-level, tokens. Score the older" in text
        assert "Tokens per PR" not in text
        assert "| Review cost" in trials.render_markdown(result, {"before": [], "after": []})
        # A free before arm has no relative change.
        free = trials.compare_arms([new], [new], resamples=10)
        assert free["usage"]["change_pct"]["cost_usd"] is None
        assert "(n/a)" in trials.render_text(free)

    def test_nothing_in_common(self) -> None:
        result = trials.compare_arms(
            [results_of(scored_pr("a", (1, 1, 1, 1)))], [results_of(scored_pr("b", (1, 1, 1, 1)))]
        )
        assert (result["prs"], result["left_out"], result["metrics"]) == (0, ["a", "b"], {})
        assert trials.compare_arms([], [])["prs"] == 0
        assert trials.relative_change(0, 5) is None
        assert trials.relative_change(2, 3) == 50.0


# --- the scratch-folder guard ---------------------------------------------------------------


class TestGuard:
    def test_refuses_the_users_data(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        local = tmp_path / "local"
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        with pytest.raises(BenchError, match="--data"):
            guard.check_scratch(None)
        for folder in (local / "assay", local / "assay" / "bench", local / "prwb"):
            with pytest.raises(BenchError, match="own data folder"):
                guard.check_scratch(folder)
        monkeypatch.setenv("ASSAY_DATA_DIR", str(tmp_path / "custom"))
        with pytest.raises(BenchError, match="own data folder"):
            guard.check_scratch(tmp_path / "custom")

    def test_refuses_a_database_it_did_not_create(self, tmp_path: Path) -> None:
        theirs = tmp_path / "theirs"
        theirs.mkdir()
        (theirs / "assay.sqlite3").write_bytes(b"")
        with pytest.raises(BenchError, match="did not create"):
            guard.check_scratch(theirs)

    def test_marks_and_accepts_a_scratch_folder(self, tmp_path: Path) -> None:
        scratch = tmp_path / "scratch"
        assert guard.check_scratch(scratch) == scratch.resolve()
        assert (scratch / "bench" / guard.MARKER).is_file()
        (scratch / "assay.sqlite3").write_bytes(b"")
        assert guard.check_scratch(scratch) == scratch.resolve()

    def test_lock_down(self, tmp_path: Path) -> None:
        services = runner.lock_down(Harness(tmp_path).services)
        with pytest.raises(BenchError, match="never posts"):
            services.github_writer("acme")
        assert services.github_owners() == []


# --- the ingest pin -------------------------------------------------------------------------


def _analyse(h: Harness, pin: dict[str, str] | None) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run = queue_analysis(session, h.services, pr)
        if pin is not None:
            run.config = {**run.config, "pin": pin}
        run_id = run.id
    run_analysis(h.services, run_id)
    return run_id


class TestIngestPin:
    def test_a_pinned_run_reviews_the_pinned_commits(self, tmp_path: Path) -> None:
        thread = {
            "id": 1,
            "user": {"login": "bob"},
            "path": "api.py",
            "line": 6,
            "side": "RIGHT",
            "body": "The answer",
            "commit_id": "x",
        }
        h = Harness(tmp_path, Scenario(existing_comments=[thread]))
        old_head = h.head_sha
        new_head = h.push_new_commit()
        assert new_head != old_head
        _analyse(h, {"base_sha": h.base_sha, "head_sha": old_head})
        with h.sessions() as session:
            snapshot = session.query(PrSnapshot).one()
            assert snapshot.head_sha == old_head
            assert snapshot.base_sha == h.base_sha
            pr = session.query(PullRequest).one()
            assert (pr.head_sha, pr.remote_head_sha) == (old_head, old_head)
            # The PR's own threads are not read for a pinned run.
            assert session.query(PrThread).count() == 0
            assert session.query(Job).filter(Job.type == "check").count() == 0

    def test_the_normal_path_reviews_the_current_head(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        new_head = h.push_new_commit()
        _analyse(h, None)
        with h.sessions() as session:
            assert session.query(PrSnapshot).one().head_sha == new_head

    def test_a_missing_pinned_commit_fails_the_run(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        with pytest.raises(Exception, match="c" * 12):
            _analyse(h, {"base_sha": h.base_sha, "head_sha": "c" * 40})

    def test_run_pin(self) -> None:
        assert run_pin({}) is None
        assert run_pin({"pin": "x"}) is None
        assert run_pin({"pin": {"base_sha": SHA_A, "head_sha": SHA_B}}) == (SHA_A, SHA_B)
        with pytest.raises(MirrorError):
            run_pin({"pin": {"base_sha": SHA_A, "head_sha": "main"}})


# --- a whole run against the fakes ----------------------------------------------------------

_KEYWORDS = ("sql", "keyerror", "token")
_REF_LINE = re.compile(r"^(\d+)\. \[L[^\]]*\] (.*)$", re.MULTILINE)


class BenchHarness(Harness):
    """The usual fakes, plus a judge that matches comments sharing a keyword."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.judge_reply: Reply | None = None
        self.judged = 0

    def respond(self, body: dict[str, Any]) -> Reply:
        schema = body.get("output_config", {}).get("format", {}).get("schema", {})
        if "matched" not in schema.get("properties", {}):
            return super().respond(body)
        self.judged += 1
        if self.judge_reply is not None:
            return self.judge_reply
        text = body["messages"][0]["content"]
        mine = text[text.index("-Generated Comment-") : text.index("-Reference Comments-")]
        refs = text[text.index("-Reference Comments-") : text.index("-Output-")]
        words = {w for w in _KEYWORDS if w in mine.lower()}
        verdicts = [
            {"number": int(n), "match": any(w in ref.lower() for w in words), "reason": "fake"}
            for n, ref in _REF_LINE.findall(refs)
        ]
        matched = [v["number"] for v in verdicts if v["match"]]
        return Reply.json({"verdicts": verdicts, "matched": matched}, model="claude-opus-5-5")


def _prepare(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[BenchHarness, Path, list[BenchPr]]:
    h = BenchHarness(tmp_path / "world")
    data_dir = guard.check_scratch(tmp_path / "scratch")
    manifest = install(monkeypatch, data_dir, fixture_bytes(h.base_sha, h.head_sha))
    _, prs = dataset.load(data_dir)
    spec = SliceSpec("tiny", languages=("python",), max_prs=1, max_repo_mb=None)
    chosen, unknown = runner.prepare_slice(data_dir, spec, manifest, prs, lambda _repo: None)
    assert [pr.key for pr in chosen] == [SHOP]
    assert unknown == []
    return h, data_dir, chosen


class TestEndToEnd:
    def test_run_then_score(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        h, data_dir, chosen = _prepare(monkeypatch, tmp_path)
        services = runner.lock_down(h.services)
        said: list[str] = []
        counts = runner.run_slice(services, data_dir, "tiny", chosen, said.append)
        assert counts == {"done": 1, "failed": 0, "skipped": 0}
        record = json.loads(runner.run_file(data_dir, "tiny", SHOP).read_bytes())
        assert record["status"] == "done"
        assert record["head_sha"] == h.head_sha
        assert record["llm_calls"] > 0
        texts = [g["text"] for g in record["generated"]]
        assert any("SQL" in t for t in texts)
        assert any("KeyError" in t for t in texts)
        assert all(g["path"] for g in record["generated"])
        assert h.github.writes() == []
        with h.sessions() as session:
            run = session.query(AnalysisRun).one()
            assert run.config["pin"] == {"base_sha": h.base_sha, "head_sha": h.head_sha}
            assert session.query(Job).one().status is JobStatus.DONE

        results = scoring.score_slice(services, data_dir, "tiny", chosen, said.append)
        assert results["evaluated"] == 1
        assert results["missing"] == []
        overall = results["overall"]
        assert overall["expected"] == 4
        # The injection, the KeyError and the token are found; the helper remark is not.
        assert overall["covered"] == 3
        assert results["by_language"]["Python"]["covered"] == 3
        assert "security" in results["by_agent"]
        assert results["prs"][0]["review_cost_usd"] > 0
        assert results["judge_model"] == "claude-opus-5-5"
        with h.sessions() as session:
            judged = session.query(LlmCall).filter(LlmCall.purpose == "bench_judge").count()
        assert judged == h.judged > 0
        report = (data_dir / "bench" / "tiny" / "report.md").read_text(encoding="utf-8")
        assert "| Overall, file-level |" in report
        assert "| Overall, line-level |" in report
        assert "| Python, line-level |" in report
        # The fixture's findings sit on their references' lines, so both metrics agree.
        assert results["overall_line"] == overall
        assert results["prs"][0]["line"]["covered"] == 3
        assert set(results["by_agent_line"]) == set(results["by_agent"])
        assert all(g["side"] == "right" for g in record["generated"])
        tokens = results["review_tokens"]
        assert set(tokens) == {"input", "cache_write", "cache_read", "output"}
        assert tokens["input"] > 0
        assert results["prs"][0]["review_tokens"] == tokens
        assert "https://github.com/acme/shop/pull/1" in report

        # Both steps resume: nothing is run or judged again.
        again = runner.run_slice(services, data_dir, "tiny", chosen, said.append)
        assert again == {"done": 0, "failed": 0, "skipped": 1}
        before = h.judged
        assert scoring.score_slice(services, data_dir, "tiny", chosen, said.append) == results
        assert h.judged == before

    def test_score_keeps_each_finding_with_intervals_and_halves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h, data_dir, chosen = _prepare(monkeypatch, tmp_path)
        services = runner.lock_down(h.services)
        runner.run_slice(services, data_dir, "tiny", chosen, print)
        results = scoring.score_slice(services, data_dir, "tiny", chosen, print)
        overall = results["overall"]
        # What the app knew about each finding is kept, with its outcome.
        findings = results["prs"][0]["findings"]
        assert len(findings) == overall["generated"]
        assert {f["severity"] for f in findings} >= {"high"}
        assert any(f["verification"] for f in findings)
        assert sum(f["hit_new"] for f in findings) == overall["matched_generated"]
        assert results["duplicates"] == sum(f["duplicate"] for f in findings)
        assert results["shown"]["generated"] == sum(f["shown"] for f in findings)
        assert results["prs"][0]["half"] in ("tune", "test")
        assert set(results["by_half"]) == {results["prs"][0]["half"]}
        low, high = results["overall_interval"]["f1"]
        assert low <= overall["f1"] <= high
        report = (data_dir / "bench" / "tiny" / "report.md").read_text(encoding="utf-8")
        assert "| As shown, file-level |" in report
        assert "| As shown, line-level |" in report
        assert results["shown_line"]["generated"] == results["shown"]["generated"]
        assert all("covered_line" in f and "hit_new_line" in f for f in findings)
        low, high = results["overall_line_interval"]["f1"]
        assert low <= results["overall_line"]["f1"] <= high
        assert "## By half" in report
        unmatched = (data_dir / "bench" / "tiny" / "unmatched.md").read_text(encoding="utf-8")
        assert unmatched.startswith("# Unmatched findings: tiny")

        # Compared with itself, the run shows no change.
        path = data_dir / "bench" / "tiny" / "results.json"
        assert cli.main(["bench", "compare", str(path), str(path)]) == 0
        assert cli.main(["bench", "compare", str(path), str(tmp_path / "none.json")]) == 1

    def test_unanchored_findings_are_left_out_unless_asked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h, data_dir, chosen = _prepare(monkeypatch, tmp_path)
        services = runner.lock_down(h.services)
        runner.run_slice(services, data_dir, "tiny", chosen, lambda _line: None)
        record = json.loads(runner.run_file(data_dir, "tiny", SHOP).read_bytes())
        # The harness's invented finding is unanchored: kept in the run, left out of the score.
        unanchored = [g for g in record["generated"] if not g["anchored"]]
        assert [g["text"].splitlines()[0] for g in unanchored] == ["Invented problem"]
        report_path = data_dir / "bench" / "tiny" / "report.md"

        results = scoring.score_slice(services, data_dir, "tiny", chosen, print)
        assert results["overall"]["generated"] == len(record["generated"]) - 1
        assert results["include_unanchored"] is False
        assert results["unanchored_excluded"] == 1
        assert results["prs"][0]["unanchored_excluded"] == 1
        assert "Unanchored findings are left out (1 in all)." in report_path.read_text("utf-8")

        counted = scoring.score_slice(
            services, data_dir, "tiny", chosen, print, include_unanchored=True
        )
        assert counted["include_unanchored"] is True
        assert counted["unanchored_excluded"] == 0
        assert counted["overall"]["generated"] == len(record["generated"])
        assert counted["prs"][0]["unanchored"] == 1
        assert "Unanchored findings are counted." in report_path.read_text("utf-8")

    def test_a_failed_judgement_leaves_the_pr_out_until_retried(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h, data_dir, chosen = _prepare(monkeypatch, tmp_path)
        services = runner.lock_down(h.services)
        runner.run_slice(services, data_dir, "tiny", chosen, lambda _line: None)
        h.judge_reply = Reply.error(400, "invalid_request_error")
        results = scoring.score_slice(services, data_dir, "tiny", chosen, lambda _line: None)
        assert results["evaluated"] == 0
        assert results["missing"][0]["reason"].startswith("judge failed")
        assert "## Missing" in (data_dir / "bench" / "tiny" / "report.md").read_text("utf-8")
        h.judge_reply = Reply(blocks=[("text", "")], stop_reason="refusal")
        refused = scoring.score_slice(services, data_dir, "tiny", chosen, lambda _line: None)
        assert refused["missing"][0]["reason"].endswith("declined to answer")
        h.judge_reply = None
        assert scoring.score_slice(services, data_dir, "tiny", chosen, print)["evaluated"] == 1

    def test_failed_and_unrun_prs_are_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h, data_dir, chosen = _prepare(monkeypatch, tmp_path)
        services = runner.lock_down(h.services)
        results = scoring.score_slice(services, data_dir, "tiny", chosen, print)
        assert results["missing"] == [{"key": SHOP, "reason": "not run yet"}]
        broken = [
            BenchPr(pr.url, pr.ref, pr.base_sha, "c" * 40, pr.language, 1, pr.references)
            for pr in chosen
        ]
        said: list[str] = []
        counts = runner.run_slice(services, data_dir, "tiny", broken, said.append)
        assert counts["failed"] == 1
        assert any("failed:" in line for line in said)
        results = scoring.score_slice(services, data_dir, "tiny", chosen, print)
        assert "not our ref" in results["missing"][0]["reason"]
        with pytest.raises(BenchError, match="no slice named"):
            scoring.score_slice(services, data_dir, "other", chosen, print)

    def test_a_slice_keeps_its_prs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _h, data_dir, chosen = _prepare(monkeypatch, tmp_path)
        manifest, prs = dataset.load(data_dir)
        spec = SliceSpec("tiny", languages=("python",), max_prs=1, max_repo_mb=None)
        assert runner.prepare_slice(data_dir, spec, manifest, prs, lambda _r: None) == (chosen, [])
        wider = SliceSpec("tiny", languages=("python",), max_prs=2, max_repo_mb=None)
        with pytest.raises(BenchError, match="other options"):
            runner.prepare_slice(data_dir, wider, manifest, prs, lambda _r: None)
        with pytest.raises(BenchError, match="lacks"):
            runner.prepare_slice(data_dir, spec, manifest, prs[1:], lambda _r: None)
        nothing = SliceSpec("none", languages=("rust",), max_repo_mb=None)
        with pytest.raises(BenchError, match=r"no PR matches these options$"):
            runner.prepare_slice(data_dir, nothing, manifest, prs, lambda _r: None)
        sized = SliceSpec("sized", languages=("python",))
        with pytest.raises(BenchError, match="2 repositories were left out"):
            runner.prepare_slice(data_dir, sized, manifest, prs, lambda _r: None)
        some = SliceSpec("some", languages=("python",), max_prs=5)
        sizes = {"acme/shop": 10, "acme/big": None}
        chosen_now, unknown = runner.prepare_slice(data_dir, some, manifest, prs, sizes.get)
        assert ([pr.key for pr in chosen_now], unknown) == ([SHOP], ["acme/big"])
        # Read back from the slice's manifest, the same answer.
        again = runner.prepare_slice(data_dir, some, manifest, prs, lambda _r: 1)
        assert again == (chosen_now, ["acme/big"])

    def test_configure_and_size_lookup(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        services = runner.lock_down(h.services)
        runner.configure(
            services,
            source="claude_code",
            models=runner.parse_models(["verifier=claude-sonnet-5-5"]),
            cap_usd=7.0,
        )
        assert services.model("verifier") == "claude-sonnet-5-5"
        with h.sessions() as session:
            assert model_source(session) == "claude_code"
        # A source chosen before is kept when none is given.
        with session_scope(h.sessions) as session:
            save_model_source(session, "api")
        runner.configure_models(services, source=None, models={})
        with h.sessions() as session:
            assert model_source(session) == "api"
        with pytest.raises(BenchError, match="ROLE=MODEL"):
            runner.parse_models(["verifier"])
        h.github.repos["acme/shop"] = "main"
        lookup = runner.size_lookup(services, "acme")
        assert lookup("acme/shop") is None  # the fake reports no size
        assert lookup("acme/missing") is None


# --- the command line -----------------------------------------------------------------------


class TestCommandLine:
    def test_refuses_the_default_folder(self, capsys: pytest.CaptureFixture[str]) -> None:
        default = Path(str(guard._protected()[0]))
        assert cli.main(["bench", "fetch", "--data", str(default)]) == 1
        assert "own data folder" in capsys.readouterr().err
        args = ["bench", "run", "--data", str(default), "--slice", "s"]
        assert cli.main(args) == 1
        assert cli.main(["bench", "score", "--data", str(default), "--slice", "s"]) == 1

    def test_fetch_run_and_score(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        h = BenchHarness(tmp_path / "world")
        content = fixture_bytes(h.base_sha, h.head_sha)
        monkeypatch.setitem(
            dataset.VERSIONS, "v2", ("data/v2/dataset.json", hashlib.sha256(content).hexdigest())
        )
        monkeypatch.setattr(dataset, "http_fetch", lambda _url: content)
        scratch = tmp_path / "scratch"
        assert cli.main(["bench", "fetch", "--data", str(scratch)]) == 0
        assert "6 reference comments on 3 PRs" in capsys.readouterr().out

        monkeypatch.setattr(runner, "bench_services", lambda _s, _o: runner.lock_down(h.services))
        args = ["bench", "run", "--data", str(scratch), "--slice", "cli", "--languages", "python"]
        args += ["--max-prs", "1", "--github-owner", "acme"]
        sizes = {"acme/shop": 10, "acme/big": None}
        monkeypatch.setattr(runner, "size_lookup", lambda _services, _owner: sizes.get)
        assert cli.main(args) == 0
        out = capsys.readouterr().out
        assert "Left out 1 repository whose size GitHub did not report (acme/big)" in out
        assert "Slice cli: 1 PR(s). Nothing is posted to GitHub." in out
        assert "1 done, 0 failed, 0 already done" in out
        assert cli.main([*args, "--same-prs-as", str(scratch)]) == 0
        assert "0 done, 0 failed, 1 already done" in capsys.readouterr().out

        monkeypatch.setattr("assay.services.build_services", lambda _settings: h.services)
        score = ["bench", "score", "--data", str(scratch), "--slice", "cli"]
        assert cli.main([*score, "--model", "verifier=claude-sonnet-5-5"]) == 0
        out = capsys.readouterr().out
        assert "1 PR(s) scored, 0 missing" in out
        assert "recall 0.750" in out
        assert cli.main([*score, "--include-unanchored"]) == 0
        results = json.loads((scratch / "bench" / "cli" / "results.json").read_bytes())
        assert results["include_unanchored"] is True
        with h.sessions() as session:
            assert model_source(session) == "claude_code"

    def test_run_needs_a_token_owner(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        install(monkeypatch, guard.check_scratch(tmp_path), fixture_bytes())
        assert cli.main(["bench", "run", "--data", str(tmp_path), "--slice", "s"]) == 2
        assert "--github-owner" in capsys.readouterr().err
        args = ["bench", "run", "--data", str(tmp_path), "--slice", "s", "--github-owner", "x"]
        assert cli.main(args) == 1
        assert "is not set" in capsys.readouterr().err


class TestCompareCommand:
    def test_two_files_or_two_arms(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        paths = []
        for n in range(3):
            path = tmp_path / f"t{n}" / "results.json"
            rows = [
                scored_pr(f"pr{i}", (4, 3, (i + n) % 4, (i + n) % 3), (4, 3, 0, 0))
                for i in range(6)
            ]
            dataset.write_json(path, results_of(*rows))
            paths.append(path)
        a, b, c = (str(p) for p in paths)
        assert cli.main(["bench", "compare", a, b]) == 0
        out = capsys.readouterr().out
        assert "Before: 1 trial(s); after: 1 trial(s). 6 PR(s)" in out
        written = paths[1].parent / "comparison.md"
        assert f"Written to {written}" in out
        assert "## File-level" in written.read_text(encoding="utf-8")

        out_file = tmp_path / "reports" / "arms.md"
        args = ["bench", "compare", "--before", a, b, "--after", c, "--out", str(out_file)]
        assert cli.main(args) == 0
        assert "Before: 2 trial(s); after: 1 trial(s)" in capsys.readouterr().out
        assert f"- Before, 2 trial(s): {a}, {b}" in out_file.read_text(encoding="utf-8")

        for wrong in ([a], [a, b, c], [a, b, "--after", c], ["--before", a]):
            assert cli.main(["bench", "compare", *wrong]) == 2
            assert "give two results files" in capsys.readouterr().err
        assert cli.main(["bench", "compare", a, str(tmp_path / "none.json")]) == 1
        other = tmp_path / "other.json"
        dataset.write_json(other, results_of(scored_pr("elsewhere", (1, 1, 1, 1))))
        assert cli.main(["bench", "compare", a, str(other)]) == 1
        assert "no PR was scored in every run" in capsys.readouterr().err

    def test_a_trial_takes_the_slice_from_another_folder(self, tmp_path: Path) -> None:
        first, second = tmp_path / "trial-1", tmp_path / "trial-2"
        manifest = {"spec": {"name": "s"}, "prs": ["k"], "dataset_sha256": "x"}
        dataset.write_json(runner.slice_dir(first, "s") / runner.SLICE_MANIFEST, manifest)
        runner.adopt_slice(second, "s", first)
        target = runner.slice_dir(second, "s") / runner.SLICE_MANIFEST
        assert dataset.read_json(target) == manifest
        # A slice already chosen in the folder is kept.
        dataset.write_json(target, {**manifest, "prs": ["mine"]})
        runner.adopt_slice(second, "s", first)
        assert dataset.read_json(target)["prs"] == ["mine"]
        with pytest.raises(BenchError, match="no slice named 'other'"):
            runner.adopt_slice(second, "other", first)


class TestRunnerCorners:
    def test_bench_services_read_with_one_token(self, tmp_path: Path) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "me"), READ_TOKEN)
        services = runner.bench_services(Settings(data_dir=tmp_path / "scratch"), "me")
        with services.github("someone-else") as rest:
            assert isinstance(rest, GitHubRest)
        assert services.git_env("someone-else") == {}
        assert services.github_owners() == []
        with pytest.raises(BenchError, match="never posts"):
            services.github_writer("me")
        assert cli._bench_token_owner(None) == "me"

    def test_a_run_whose_job_ended_gets_a_new_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h, _data_dir, chosen = _prepare(monkeypatch, tmp_path)
        services = runner.lock_down(h.services)
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, services, chosen[0].ref)
            queue_analysis(session, services, pr, full=True)
            session.query(Job).one().status = JobStatus.FAILED
        record = runner.run_pr(services, chosen[0])
        assert record["status"] == "done"
        with h.sessions() as session:
            assert [j.status for j in session.query(Job).order_by(Job.id)] == [
                JobStatus.FAILED,
                JobStatus.DONE,
            ]

    def test_a_run_paused_at_the_usage_limit_is_waited_for(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h, _data_dir, chosen = _prepare(monkeypatch, tmp_path)
        services = runner.lock_down(h.services)
        real = runner.run_analysis
        calls: list[int] = []

        def pausing(services_: Any, run_id: int) -> None:
            calls.append(run_id)
            if len(calls) == 1:
                # As the app pauses a run at the usage limit, before any stage ran.
                with session_scope(services_.sessions) as session:
                    run = session.get(AnalysisRun, run_id)
                    assert run is not None
                    until = datetime.now(UTC) + timedelta(seconds=90)
                    run.status = RunStatus.PAUSED
                    run.config = {
                        **run.config,
                        "paused": {"until": until.isoformat(), "stage": "ingest"},
                    }
                return
            real(services_, run_id)

        monkeypatch.setattr(runner, "run_analysis", pausing)
        waits: list[float] = []
        record = runner.run_pr(services, chosen[0], sleep=waits.append)
        assert record["status"] == "done", record.get("error")
        assert len(calls) == 2
        assert calls[0] == calls[1]
        assert len(waits) == 1
        assert 120 <= waits[0] <= 151

    def test_comments_on_files_without_references_are_not_judged(self, tmp_path: Path) -> None:
        h = BenchHarness(tmp_path / "world")
        pr = bench_pr("https://github.com/acme/shop/pull/1", "Python", 10)
        generated = [Generated("elsewhere.py", 1, 1, "SQL injection")]
        judged = scoring.judge_pr(h.services, pr, generated, tmp_path / "j.json", workers=2)
        assert judged.matches == [[]]
        assert (judged.judge_calls, h.judged) == (0, 0)


class TestSettingOverrides:
    def test_fields_take_their_type(self, tmp_path: Path) -> None:
        base = Settings(data_dir=tmp_path)
        changed = runner.override_settings(
            base,
            [
                "default_repo_effort=low",
                "reviewer_tools=all",
                "reviewer_tool_turns=4",
                "combine_reviewers=false",
            ],
        )
        assert changed.default_repo_effort == "low"
        assert changed.reviewer_tools == "all"
        assert changed.reviewer_tool_turns == 4
        assert changed.combine_reviewers is False
        assert runner.override_settings(base, []) == base

    def test_unknown_or_wrong_values_are_refused(self, tmp_path: Path) -> None:
        base = Settings(data_dir=tmp_path)
        for pair in ("nonsense=1", "data_dir=x", "reviewer_tools", "reviewer_tool_turns=many"):
            with pytest.raises(guard.BenchError):
                runner.override_settings(base, [pair])
        with pytest.raises(guard.BenchError):
            runner.override_settings(base, ["combine_reviewers=maybe"])
