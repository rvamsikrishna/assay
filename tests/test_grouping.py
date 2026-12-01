"""Group-based review for large PRs: the grouping rules, the model's grouping and its checks,
group packs, and a large PR through the whole pipeline (every file reviewed, per group)."""

from __future__ import annotations

import itertools
from collections import Counter
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sqlalchemy import select

from assay.analysis.context_pack import (
    OVER_BUDGET,
    PackExtras,
    PrDescription,
    build_context_pack,
    elsewhere_summary,
    reduces_coverage,
    render_file_diff,
)
from assay.app_settings import save_review_effort, save_reviews_test_files, save_spending
from assay.config import Settings
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    LlmCall,
    RawFinding,
    RunStatus,
)
from assay.git.diff_parse import DiffFile, parse_diff
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import agent_facts, get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.budget import Estimate, estimate
from assay.pipeline.grouping import (
    FULL_GROUPS_KEY,
    GROUPING_KEY,
    GROUPS_KEY,
    MAX_FILES_PER_GROUP,
    FileSize,
    ReviewGroup,
    clusters,
    label_for,
    over_budget,
    parse_model_groups,
    rule_groups,
    subject_of,
    windows,
)
from assay.pipeline.planning import LEAN_NO_PLAN, PLAN_KEY, plan_text
from assay.pipeline.specialists import across_groups
from assay.review.verdict import compute_verdict
from assay.web.views import live_agents, run_view
from tests.harness import NUMBER, Harness, Scenario, agent_slug, combined_slugs, pack_text
from tests.llm_fake import Reply

PR = PrDescription("Big change", "Many files.", "dev", "main", "feature", "acme/shop")
CAP_REASON = "the spending cap for this analysis was reached"


def _added(path: str, lines: int, width: int = 20) -> str:
    body = "".join(f"+{'x' * width} {n}\n" for n in range(lines))
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{lines} @@\n{body}"
    )


def _files(spec: dict[str, int]) -> list[DiffFile]:
    return parse_diff("".join(_added(path, lines) for path, lines in spec.items()))


def _sizes(files: list[DiffFile], each: int | None = None) -> dict[str, FileSize]:
    return {f.path: FileSize(each if each is not None else len(render_file_diff(f))) for f in files}


def _many_hunks(path: str, hunks: int) -> DiffFile:
    parts = [f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"]
    for n in range(hunks):
        start = 1 + n * 20
        parts.append(f"@@ -{start},1 +{start},2 @@\n ctx {n}\n+added line number {n}\n")
    (diff_file,) = parse_diff("".join(parts))
    return diff_file


def _every_file_once(groups: list[ReviewGroup], paths: list[str]) -> None:
    whole = [p for g in groups if g.window is None for p in g.files]
    split = {g.files[0] for g in groups if g.window is not None}
    assert sorted(whole + sorted(split)) == sorted(paths)
    assert len(whole) == len(set(whole))


class TestRelations:
    def test_test_files_name_what_they_test(self) -> None:
        assert subject_of("tests/test_orders.py") == "orders"
        assert subject_of("pkg/orders_test.go") == "orders"
        assert subject_of("web/view.test.ts") == "view"
        assert subject_of("web/view.spec.tsx") == "view"
        assert subject_of("src/test/java/OrderServiceTest.java") == "orderservice"
        assert subject_of("web/__tests__/view.ts") == "view"
        assert subject_of("shop/orders.py") is None
        assert subject_of("shop/latest.py") is None
        assert subject_of("Test.java") is None

    def test_related_files_cluster(self) -> None:
        paths = [
            "shop/orders.py",
            "tests/test_orders.py",
            "web/view.ts",
            "web/view.test.ts",
            "native/codec.h",
            "native/codec.c",
            "svc/IPayments.cs",
            "svc/Payments.cs",
            "svc/OrderServiceImpl.java",
            "svc/OrderService.java",
            "svc/store_impl.go",
            "svc/store.go",
            "web/locales/en.json",
            "web/locales/fr.json",
            "conf/messages_en.properties",
            "conf/messages_de.properties",
            "lonely.md",
        ]
        found = {tuple(c) for c in clusters(paths)}
        assert ("shop/orders.py", "tests/test_orders.py") in found
        assert ("web/view.ts", "web/view.test.ts") in found
        assert ("native/codec.c", "native/codec.h") in found
        assert ("svc/IPayments.cs", "svc/Payments.cs") in found
        assert ("svc/OrderService.java", "svc/OrderServiceImpl.java") in found
        assert ("svc/store.go", "svc/store_impl.go") in found
        assert ("web/locales/en.json", "web/locales/fr.json") in found
        assert ("conf/messages_de.properties", "conf/messages_en.properties") in found
        assert ("lonely.md",) in found

    def test_a_test_joins_the_closest_source(self) -> None:
        found = clusters(["a/util.py", "b/util.py", "b/tests/test_util.py"])
        assert ["b/util.py", "b/tests/test_util.py"] in found
        assert ["a/util.py"] in found

    def test_labels(self) -> None:
        assert label_for(["api/x.py"]) == "api/x.py"
        assert label_for(["api/x.py", "api/v1/y.py"]) == "api/"
        assert label_for(["api.py", "config.py", "shop/a.py"]) == "api.py, config.py, shop/"
        assert label_for(["a/1", "b/2", "c/3", "d/4", "e/5"]) == "a/, b/, c/ and 2 more"


class TestRuleGroups:
    def test_every_file_once_and_tests_stay_with_sources(self) -> None:
        files = _files(
            {
                "api/orders.py": 30,
                "api/cart.py": 30,
                "tests/test_orders.py": 20,
                "web/view.ts": 30,
                "web/view.test.ts": 20,
            }
        )
        sizes = _sizes(files)
        budget = sizes["api/orders.py"].total * 3
        groups, _mixed = rule_groups(files, sizes, budget)
        _every_file_once(groups, [f.path for f in files])
        with_orders = next(g for g in groups if "api/orders.py" in g.files)
        assert "tests/test_orders.py" in with_orders.files
        with_view = next(g for g in groups if "web/view.ts" in g.files)
        assert "web/view.test.ts" in with_view.files
        for group in groups:
            assert sum(sizes[p].total for p in group.files) <= budget

    def test_at_most_ten_files_a_group(self) -> None:
        files = _files({f"pkg/m{n:02}.py": 2 for n in range(25)})
        groups, mixed = rule_groups(files, _sizes(files, each=1), budget=10_000)
        _every_file_once(groups, [f.path for f in files])
        assert [len(g.files) for g in groups] == [10, 10, 5]
        assert not mixed
        assert {g.label for g in groups} == {"pkg/"}

    def test_the_budget_splits_groups(self) -> None:
        files = _files({f"pkg/m{n}.py": 2 for n in range(6)})
        groups, _mixed = rule_groups(files, _sizes(files, each=100), budget=250)
        assert [len(g.files) for g in groups] == [2, 2, 2]

    def test_unrelated_folders_are_mixed_only_to_fill_a_group(self) -> None:
        files = _files({"a/x.py": 2, "b/y.py": 2, "c/z.py": 2})
        groups, mixed = rule_groups(files, _sizes(files, each=10), budget=1000)
        assert len(groups) == 1
        assert mixed
        groups, mixed = rule_groups(files, _sizes(files, each=10), budget=15)
        assert len(groups) == 3
        assert not mixed

    def test_a_file_over_the_budget_is_split_into_windows(self) -> None:
        huge = _many_hunks("core/engine.py", 9)
        small = _files({"core/util.py": 3})
        files = [huge, *small]
        sizes = _sizes(files)
        budget = sizes["core/engine.py"].diff // 3
        groups, _mixed = rule_groups(files, sizes, budget)
        parts = [g for g in groups if g.window is not None]
        assert len(parts) >= 3
        assert [g.window[2] for g in parts if g.window] == list(range(1, len(parts) + 1))
        # Every hunk in exactly one window, in order.
        spans = [(g.window[0], g.window[1]) for g in parts if g.window]
        assert spans[0][0] == 0
        assert spans[-1][1] == len(huge.hunks)
        assert all(a[1] == b[0] for a, b in itertools.pairwise(spans))
        assert parts[0].label == f"core/engine.py (part 1 of {len(parts)})"
        assert parts[0].describe(2, 5) == f"group 2 of 5: core/engine.py (part 1 of {len(parts)})"
        _every_file_once(groups, ["core/engine.py", "core/util.py"])
        # Each window's pack repeats the file header and shows only its hunks.
        for number, group in enumerate(parts, start=1):
            pack = build_context_pack(
                PR, files, lambda _p: None, group=group.pack_group(number, len(groups))
            )
            assert "### core/engine.py (modified" in pack.text
            assert f"[shown in part: part {number} of {len(parts)}]" in pack.text
            start, end, _part, _parts = group.window or (0, 0, 0, 0)
            assert f"+ added line number {start}\n" in pack.text
            assert f"+ added line number {end}\n" not in pack.text
            assert pack.files_included == ["core/engine.py"]

    def test_one_huge_hunk_is_one_window(self) -> None:
        (huge,) = _files({"big.py": 50})
        assert windows(huge, budget=10) == [ReviewGroup("big.py", ("big.py",))]

    def test_files_over_the_budget_are_kept_beside_the_models_groups(self) -> None:
        # The model is shown only the files within the budget; the others come back from the
        # rules' groups: a file split into windows, and one with a single hunk, which has none.
        split = _many_hunks("core/engine.py", 9)
        (single,) = _files({"core/blob.py": 60})
        (small,) = _files({"core/util.py": 3})
        files = [split, single, small]
        sizes = _sizes(files)
        budget = min(sizes["core/engine.py"].diff, sizes["core/blob.py"].diff) // 2
        assert sizes["core/util.py"].diff <= budget
        groups, _mixed = rule_groups(files, sizes, budget)
        kept = over_budget(groups, sizes, budget)
        assert {p for g in kept for p in g.files} == {"core/engine.py", "core/blob.py"}
        assert ReviewGroup("core/blob.py", ("core/blob.py",)) in kept
        assert all(g.window is not None for g in kept if g.files == ("core/engine.py",))

    def test_groups_round_trip(self) -> None:
        group = ReviewGroup("x.py (part 1 of 2)", ("x.py",), (0, 3, 1, 2))
        data = group.to_json()
        assert data["windows"] == [{"path": "x.py", "hunks": [0, 3], "part": 1, "parts": 2}]
        assert ReviewGroup.from_json(data) == group
        whole = ReviewGroup("api/", ("api/a.py", "api/b.py"))
        assert whole.to_json() == {"label": "api/", "files": ["api/a.py", "api/b.py"]}
        assert whole.describe(1, 3) == "group 1 of 3: api/ (2 files)"


class TestModelGroups:
    PATHS: ClassVar[list[str]] = [f"p/f{n}.py" for n in range(14)]

    def _parse(self, data: object, *, each: int = 1, budget: int = 1000) -> list[ReviewGroup]:
        sizes = {p: FileSize(each) for p in self.PATHS}
        groups = parse_model_groups(data, self.PATHS, sizes, budget)
        assert groups is not None
        return groups

    def test_bad_indexes_duplicates_and_missing_files(self) -> None:
        groups = self._parse(
            {
                "file_groups": [
                    {"label": "  models\n and views ", "files": [0, 1, 99, -1, True, "2", 1]},
                    {"label": "", "files": [1, 3]},
                    {"label": "nothing valid", "files": [42]},
                    "not a group",
                    {"label": "no files"},
                ]
            }
        )
        assert groups[0] == ReviewGroup("models and views", ("p/f0.py", "p/f1.py"))
        # A file already placed stays in its first group; an empty label is made from paths.
        assert groups[1] == ReviewGroup("p/f3.py", ("p/f3.py",))
        rest = [g.files for g in groups[2:]]
        assert rest == [(p,) for p in self.PATHS if p not in {"p/f0.py", "p/f1.py", "p/f3.py"}]
        placed = [p for g in groups for p in g.files]
        assert sorted(placed) == sorted(self.PATHS)

    def test_big_groups_are_cut(self) -> None:
        groups = self._parse({"file_groups": [{"label": "all", "files": list(range(14))}]})
        assert [(g.label, len(g.files)) for g in groups] == [
            ("all (1 of 2)", 10),
            ("all (2 of 2)", 4),
        ]
        assert MAX_FILES_PER_GROUP == 10
        over = self._parse(
            {"file_groups": [{"label": "all", "files": list(range(4))}]}, each=100, budget=250
        )
        assert [len(g.files) for g in over[:2]] == [2, 2]

    def test_no_list_of_groups(self) -> None:
        sizes = {p: FileSize(1) for p in self.PATHS}
        assert parse_model_groups({"groups": []}, self.PATHS, sizes, 100) is None
        assert parse_model_groups(None, self.PATHS, sizes, 100) is None


class TestGroupPack:
    def test_the_pack_shows_only_its_group(self) -> None:
        files = _files({"api/a.py": 30, "api/b.py": 30, "web/c.ts": 30})
        group = ReviewGroup("api/", ("api/a.py", "api/b.py")).pack_group(1, 2)
        # A budget below the group's own diffs: the group's diffs are still all shown.
        pack = build_context_pack(PR, files, lambda _p: b"x\n", max_chars=10, group=group)
        assert pack.files_included == ["api/a.py", "api/b.py"]
        assert OVER_BUDGET not in pack.files_skipped.values()
        assert pack.complete
        # Other groups' files are counted by folder, not listed one by one.
        assert "- web/c.ts" not in pack.text
        assert "1 other changed file(s), reviewed in other groups:" in pack.text
        assert "- web/: 1 file(s)" in pack.text
        assert "### web/c.ts" not in pack.text
        assert "This is group 1 of 2: api/." in pack.text
        assert "<review_group>" in pack.text

    def test_other_groups_files_are_counted_by_folder(self) -> None:
        paths = [f"src/api/f{n}.py" for n in range(3)] + ["src/web/x.ts", "README.md"]
        assert elsewhere_summary(paths).splitlines() == [
            "- src/api/: 3 file(s)",
            "- (top level): 1 file(s)",
            "- src/web/: 1 file(s)",
        ]
        many = [f"d{n}/f.py" for n in range(30)]
        summary = elsewhere_summary(many).splitlines()
        assert len(summary) == 26
        assert summary[-1] == "- other folders: 5 file(s)"

    def test_a_group_carries_only_its_own_call_sites(self) -> None:
        files = _files({"api/a.py": 3, "web/c.ts": 3})
        sites = [
            {"symbol": s, "defined_in": p, "total": 0, "too_common": False, "hits": []}
            for s, p in (("handler", "api/a.py"), ("paint_widget", "web/c.ts"))
        ]
        group = ReviewGroup("api/", ("api/a.py",)).pack_group(1, 2)
        extras = PackExtras(call_sites=sites)
        pack = build_context_pack(PR, files, lambda _p: None, extras, group=group)
        assert "### handler (changed in api/a.py)" in pack.own
        assert "paint_widget" not in pack.text
        # The PR-wide part comes first and holds nothing of the group's.
        assert pack.text == pack.shared + pack.own
        assert "<review_group>" not in pack.shared
        whole = build_context_pack(PR, files, lambda _p: None, extras)
        assert whole.shared_chars == 0
        assert "paint_widget" in whole.text

    def test_no_group_no_change(self) -> None:
        files = _files({"api/a.py": 3})
        assert "<review_group>" not in build_context_pack(PR, files, lambda _p: None).text

    def test_coverage_reasons(self) -> None:
        assert reduces_coverage(OVER_BUDGET)
        assert reduces_coverage("its review group failed")
        assert not reduces_coverage("binary")


class TestAcrossGroups:
    def test_repeats_between_groups_go_but_not_within_one(self) -> None:
        a = {"path": "x.py", "title": "Leak", "quote": "open(f)"}
        same_quote = {"path": "x.py", "title": "File left open", "quote": "open(f)"}
        other_file = {"path": "y.py", "title": "Leak", "quote": "open(f)"}
        twice = {"path": "x.py", "title": "Leak", "quote": "open(g)"}
        assert across_groups([[a, twice], [same_quote, other_file]]) == [a, twice, other_file]


class TestEstimate:
    def test_agents_times_groups(self) -> None:
        one = _estimate()
        grouped = _estimate(group_chars=[200_000] * 4, grouping_call=True)
        assert (one.groups, one.grouping) == (1, False)
        assert (grouped.groups, grouped.grouping) == (4, True)
        # About 2.3 characters a token, as measured on real packs.
        assert grouped.pack_tokens == 4 * int(200_000 / 2.3)
        assert grouped.usd > one.usd
        planned = _estimate(group_chars=[200_000] * 4, plan=True)
        assert planned.usd > _estimate(group_chars=[200_000] * 4).usd


def _estimate(
    *, group_chars: list[int] | None = None, grouping_call: bool = False, plan: bool = False
) -> Estimate:
    return estimate(
        400_000,
        3,
        specialist_model="claude-sonnet-5-5",
        verifier_model="claude-sonnet-5-5",
        small_model="claude-haiku-5-5",
        max_verifications=5,
        plan=plan,
        group_chars=group_chars,
        grouping_call=grouping_call,
    )


# --- a large PR through the pipeline --------------------------------------------------------


def _py(name: str, count: int) -> str:
    return "".join(f"def {name}_{n}(value):\n    return value + {n}\n\n" for n in range(count))


BIG_PR = {
    "shop/orders.py": _py("order", 10),
    "shop/cart.py": _py("cart", 10),
    "tests/test_orders.py": _py("test_order", 6),
    "web/view.ts": "".join(f"export const view{n} = (x: number) => x + {n};\n" for n in range(25)),
    "web/view.test.ts": "".join(
        f"test('v{n}', () => expect(view{n}(1)).toBe({n + 1}));\n" for n in range(12)
    ),
    "web/locales/en.json": "{\n"
    + "".join(f'  "k{n}": "hello {n}",\n' for n in range(8))
    + '  "end": "x"\n}\n',
    "web/locales/fr.json": "{\n"
    + "".join(f'  "k{n}": "bonjour {n}",\n' for n in range(8))
    + '  "end": "x"\n}\n',
}
REVIEWABLE = sorted(["api.py", "config.py", *BIG_PR])
# With this budget the rules make four groups of related files without mixing folders; with
# the smaller one they must mix folders, so the model is asked.
RULES_BUDGET = 2500
MIXED_BUDGET = 1250


def _harness(tmp_path: Path, budget: int = RULES_BUDGET, **scenario: Any) -> Harness:
    """The large PR, with its test files reviewed: grouping keeps tests with their sources."""
    h = Harness(tmp_path, Scenario(head_files=BIG_PR, max_context_chars=budget, **scenario))
    with session_scope(h.sessions) as session:
        repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
        save_reviews_test_files(session, repo_id, True)
    return h


def _queue(h: Harness, **config: Any) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run = queue_analysis(session, h.services, pr)
        run.config = {**run.config, **config}
        return run.id


def _analyse(h: Harness, *, approve: bool = True, **config: Any) -> int:
    """Queue and run an analysis; approved, unless the test is about the cost estimate."""
    run_id = _queue(h, **({"approved": True} if approve else {}), **config)
    run_analysis(h.services, run_id)
    return run_id


def _run(h: Harness, run_id: int) -> AnalysisRun:
    with h.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        session.expunge(run)
        return run


def _rows(h: Harness, run_id: int) -> dict[str, AgentRun]:
    with h.sessions() as session:
        rows = session.scalars(select(AgentRun).where(AgentRun.run_id == run_id)).all()
        for row in rows:
            session.expunge(row)
        return {row.agent_slug: row for row in rows}


def _reviews(h: Harness, start: int = 0) -> list[dict[str, Any]]:
    return [r for r in h.anthropic.requests[start:] if agent_slug(r) is not None]


def _group_of(request: dict[str, Any]) -> int:
    text = request["system"][1]["text"]
    marker = "This is group "
    return int(text[text.index(marker) + len(marker) :].split(" ", 1)[0])


def _purposes(h: Harness) -> list[str]:
    with h.sessions() as session:
        return list(session.scalars(select(LlmCall.purpose).order_by(LlmCall.id)))


class TestLeanGroups:
    def test_one_pass_and_rules_pick_the_groups(self, tmp_path: Path) -> None:
        # Medium effort: each agent once per group, no second round and no plan. An agent
        # with file rules (the API and database reviewers, asked on their own as combining is
        # off here) reviews only the groups its rules match.
        h = _harness(tmp_path, effort="medium")
        run_id = _analyse(h)
        per_agent = Counter(agent_slug(r) for r in _reviews(h))
        assert {per_agent[s] for s in ("security", "correctness", "maintainability")} == {4}
        assert 0 < per_agent["api"] < 4
        assert 0 < per_agent["database"] < 4
        assert not any("<already_raised>" in str(r["messages"]) for r in _reviews(h))
        assert "plan" not in _purposes(h)
        assert _run(h, run_id).config[PLAN_KEY]["reason"] == LEAN_NO_PLAN
        rows = _rows(h, run_id)
        database = [line["text"] for line in rows["database"].activity]
        assert any(t.endswith(": nothing here for this reviewer") for t in database)
        assert len(rows["database"].group_results["done"]) == 4

    def test_combined_groups_ask_everyone_at_once_on_the_reviewers_model(
        self, tmp_path: Path
    ) -> None:
        h = _harness(tmp_path, combine=True)
        _analyse(h)
        combined = [r for r in h.anthropic.requests if combined_slugs(r)]
        assert len(combined) == 4
        assert {"security", "correctness"} <= set(combined_slugs(combined[0]))
        assert {r["model"] for r in combined} == {h.services.model("specialist")}
        alone = Counter(agent_slug(r) for r in _reviews(h))
        assert alone["security"] == alone["correctness"] == 0
        # The database reviewer, which has the schema, still reviews on its own: only the
        # groups its rules match, on the same model, so it reads the combined call's cache.
        assert 0 < alone["database"] < 4
        assert {r["model"] for r in _reviews(h)} == {h.services.model("specialist")}


class TestReviewersWithTools:
    def test_a_group_reviewer_reads_code_then_answers(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, reviewer_reads="shop/orders.py")
        run_id = _analyse(h)
        reviews = _reviews(h)
        assert reviews
        assert all({t["name"] for t in r["tools"]} >= {"read_file", "search_code"} for r in reviews)
        # Each reviewer read once, then answered with the read in its history.
        answered = [r for r in reviews if "tool_result" in str(r["messages"][-1]["content"])]
        assert len(answered) == len(reviews) // 2
        assert "rounds of tool calls" in str(reviews[0]["messages"][0]["content"])
        security = _rows(h, run_id)["security"]
        assert security.status is AgentRunStatus.DONE, security.error
        lines = [line["text"] for line in security.activity]
        assert any("shop/orders.py" in t for t in lines)
        with h.sessions() as session:
            found = session.scalars(
                select(RawFinding.payload).where(RawFinding.agent_run_id == security.id)
            ).all()
        assert len(found) == 2

    def test_a_reviewer_that_never_answers_reviews_the_diff_alone(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, reviewer_reads="shop/orders.py", reviewer_loops=True)
        run_id = _analyse(h)
        security = _rows(h, run_id)["security"]
        assert security.status is AgentRunStatus.DONE, security.error
        lines = [line["text"] for line in security.activity]
        assert any(t.endswith("reviewing the diff alone") for t in lines)
        # The fallback asks without tools, so the group is reviewed after all.
        assert any("tools" not in r for r in _reviews(h))

    def test_off_reviews_groups_without_tools(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, reviewer_tools="off")
        _analyse(h)
        assert _reviews(h)
        assert not any("tools" in r for r in _reviews(h))

    def test_a_pr_that_fits_one_pack_reads_code_only_when_set_to_all(self, tmp_path: Path) -> None:
        # The app's default gives every reviewer the tools; the harness keeps them to groups.
        assert Settings(data_dir=tmp_path).reviewer_tools == "all"
        small = Harness(tmp_path / "groups", Scenario(reviewer_tools="groups"))
        _analyse(small)
        assert "tools" not in small.agent_requests()["security"]
        everywhere = Harness(tmp_path / "all", Scenario(reviewer_tools="all"))
        _analyse(everywhere)
        assert "tools" in everywhere.agent_requests()["security"]
        # The contract agent and PR-Agent never get the tools.
        assert not reads_code_for_slug(everywhere, "contract")


def reads_code_for_slug(h: Harness, slug: str) -> bool:
    return any("tools" in r for r in h.anthropic.requests if agent_slug(r) == slug)


class TestLargePr:
    def test_every_file_is_reviewed_in_groups(self, tmp_path: Path) -> None:
        h = _harness(tmp_path)
        run_id = _analyse(h)
        run = _run(h, run_id)
        assert run.status is RunStatus.DONE
        groups = [ReviewGroup.from_json(g) for g in run.config[GROUPS_KEY]]
        assert len(groups) == 4
        assert run.config[GROUPING_KEY]["method"] == "rules"
        assert "grouping" not in _purposes(h)
        assert sorted(p for g in groups for p in g.files) == REVIEWABLE
        with_orders = next(g for g in groups if "shop/orders.py" in g.files)
        assert "tests/test_orders.py" in with_orders.files

        rows = _rows(h, run_id)
        reviewers = {slug for slug, row in rows.items() if row.group_results}
        assert {"security", "correctness", "maintainability"} <= reviewers
        for slug in reviewers:
            row = rows[slug]
            assert row.status is AgentRunStatus.DONE, (slug, row.error)
            assert sorted(row.files_examined) == REVIEWABLE
            assert all(s["reason"] != OVER_BUDGET for s in row.files_skipped)
            assert row.group_results["total"] == 4
            assert len(row.group_results["done"]) == 4

        # Within a group, every agent sends the same cached pack.
        requests = _reviews(h)
        # The PR-wide part of every group's pack is the same bytes, cached as its own block,
        # so each group reads it from the cache instead of writing it again.
        by_group: dict[int, set[str]] = {}
        shared: set[str] = set()
        for request in requests:
            assert all(b["cache_control"]["type"] == "ephemeral" for b in request["system"][:2])
            shared.add(request["system"][0]["text"])
            by_group.setdefault(_group_of(request), set()).add(request["system"][1]["text"])
        assert len(shared) == 1
        assert "<review_group>" not in next(iter(shared))
        assert sorted(by_group) == [1, 2, 3, 4]
        assert all(len(texts) == 1 for texts in by_group.values())
        assert len({next(iter(t)) for t in by_group.values()}) == 4
        for texts in by_group.values():
            assert "reviewed in other groups:" in next(iter(texts))

        # The fake repeats its findings in every group; each agent keeps them once.
        with h.sessions() as session:
            titles = list(
                session.scalars(
                    select(RawFinding.payload).where(RawFinding.agent_run_id == rows["security"].id)
                )
            )
        assert len(titles) == 2

        security = [line["text"] for line in rows["security"].activity]
        assert security[0] == "reviewing in 4 groups"
        assert "group 1 of 4: api.py, config.py (2 files)" in security
        assert security[-1] == "found 2 findings"

        with h.sessions() as session:
            done = session.get(AnalysisRun, run_id)
            assert done is not None
            live = {a["slug"]: a for a in live_agents(session, done)}
            view = run_view(done)
        assert live["security"]["group_progress"] == {"done": 4, "total": 4}
        assert view is not None
        assert view["groups"]["method"] == "rules"
        assert view["groups"]["groups"][0]["label"] == "api.py, config.py"
        assert view["groups"]["groups"][0]["part"] is None

    def test_explain_and_diagram_stay_whole_pr(self, tmp_path: Path) -> None:
        h = _harness(tmp_path)
        _analyse(h)
        for request in h.anthropic.requests:
            schema = request.get("output_config", {}).get("format", {}).get("schema", {})
            if "reading_order" in schema.get("properties", {}):
                assert "<review_group>" not in pack_text(request)

    def test_a_small_pr_is_not_grouped(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        run_id = _analyse(h)
        run = _run(h, run_id)
        assert run.config[GROUPS_KEY] == []
        assert GROUPING_KEY not in run.config
        assert all(not row.group_results for row in _rows(h, run_id).values())
        assert all("<review_group>" not in pack_text(r) for r in _reviews(h))

    def test_the_model_groups_when_the_rules_mix_folders(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, MIXED_BUDGET)
        run_id = _analyse(h)
        run = _run(h, run_id)
        assert _purposes(h).count("grouping") == 1
        assert run.config[GROUPING_KEY]["method"] == "model"
        groups = [ReviewGroup.from_json(g) for g in run.config[GROUPS_KEY]]
        # The harness groups by folder; shop is over the budget, so it is cut. web/view.ts is
        # over the budget on its own: the model is not shown it, and it is a group of its own.
        assert [g.label for g in groups] == [
            "root files",
            "shop files (1 of 2)",
            "shop files (2 of 2)",
            "tests files",
            "web/locales files",
            "web files",
            "web/view.ts",
        ]
        assert sorted(p for g in groups for p in g.files) == REVIEWABLE
        for row in _rows(h, run_id).values():
            if row.group_results:
                assert sorted(row.files_examined) == REVIEWABLE

    def test_a_bad_grouping_answer_falls_back_to_the_rules(self, tmp_path: Path) -> None:
        h = _harness(
            tmp_path, MIXED_BUDGET, grouping_reply=Reply.error(400, "invalid_request_error")
        )
        run = _run(h, _analyse(h))
        assert run.status is RunStatus.DONE
        assert run.config[GROUPING_KEY]["method"] == "rules"
        assert run.config[GROUPING_KEY]["reason"].startswith("the grouping call failed")
        groups = [ReviewGroup.from_json(g) for g in run.config[GROUPS_KEY]]
        assert sorted(p for g in groups for p in g.files) == REVIEWABLE

    def test_unusable_indexes_still_cover_every_file(self, tmp_path: Path) -> None:
        reply = Reply.json(
            {"file_groups": [{"label": "odd", "files": [0, 0, 77]}]}, model="claude-haiku-5-5"
        )
        h = _harness(tmp_path, MIXED_BUDGET, grouping_reply=reply)
        run = _run(h, _analyse(h))
        groups = [ReviewGroup.from_json(g) for g in run.config[GROUPS_KEY]]
        assert groups[0].label == "odd"
        assert sorted(p for g in groups for p in g.files) == REVIEWABLE

    def test_a_plan_for_each_group(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, effort="high")
        run_id = _analyse(h)
        plans = [r for r in h.anthropic.requests if "risks" in str(r.get("output_config"))]
        assert len(plans) == 4
        plan_packs = {_group_of(p): pack_text(p) for p in plans}
        config = _run(h, run_id).config
        record = config[PLAN_KEY]
        assert record["written"] is True
        assert len(record["groups"]) == 4
        # Only the first group shows api.py and config.py, which the harness plans for.
        assert {r["path"] for r in record["risks"]} == {"api.py", "config.py"}
        for request in _reviews(h):
            if "<already_raised>" in str(request["messages"]):
                continue
            number = _group_of(request)
            # The plan's call wrote the group's cache entry; its plan follows the pack.
            assert pack_text(request) == plan_packs[number]
            assert request["system"][2]["text"] == plan_text(config, number - 1)
        assert plan_text(config) is None

    def test_resume_reviews_only_unfinished_groups(self, tmp_path: Path) -> None:
        h = _harness(tmp_path)
        run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            row = session.scalars(
                select(AgentRun).where(
                    AgentRun.run_id == run_id, AgentRun.agent_slug == "correctness"
                )
            ).one()
            stored = dict(row.group_results)
            done = dict(stored["done"])
            del done["3"]
            row.group_results = {**stored, "done": done}
            row.status = AgentRunStatus.RUNNING
            row.finished_at = None
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.status, run.stage = RunStatus.RUNNING, "plan"
        before = len(h.anthropic.requests)
        run_analysis(h.services, run_id)
        again = _reviews(h, before)
        assert [(agent_slug(r), _group_of(r)) for r in again] == [("correctness", 4)]
        correctness = _rows(h, run_id)["correctness"]
        assert correctness.status is AgentRunStatus.DONE
        assert sorted(correctness.files_examined) == REVIEWABLE
        steps = [line["text"] for line in correctness.activity]
        assert steps[0] == "resuming: 3 of 4 groups done earlier"
        assert steps[1].startswith("group 4 of 4: ")

    def test_the_spending_cap_skips_the_remaining_groups(self, tmp_path: Path) -> None:
        costly = Reply.json(
            {"findings": [], "files_examined": [], "categories_checked": ["security"]},
            output_tokens=400_000,
        )
        h = _harness(tmp_path, agent_replies={"security": costly})
        run_id = _analyse(h, cost_cap=1.0, ask_above=None)
        run = _run(h, run_id)
        assert run.config["cap_reached"] is True
        groups = [ReviewGroup.from_json(g) for g in run.config[GROUPS_KEY]]
        first = set(groups[0].files)
        rows = _rows(h, run_id)
        security = rows["security"]
        assert security.status is AgentRunStatus.PARTIAL
        assert sorted(security.files_examined) == sorted(first)
        reason = f"its review group was not run: {CAP_REASON}"
        skipped = {s["path"]: s["reason"] for s in security.files_skipped}
        for path in set(REVIEWABLE) - first:
            assert skipped[path] == reason
        assert security.error is not None
        assert "3 of 4 groups not run" in security.error
        assert f"group 2 of 4: {groups[1].label} (" in " ".join(
            line["text"] for line in security.activity
        )
        assert {_group_of(r) for r in _reviews(h)} == {1}
        facts = agent_facts(security)
        assert set(facts.files_skipped) == set(REVIEWABLE) - first
        verdict, reasons = compute_verdict([], [facts])
        assert any("security" in r for r in reasons)
        assert verdict.value != "safe"

    def test_a_failed_group_marks_its_files_not_reviewed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = _harness(tmp_path)
        failing = Reply.error(400, "invalid_request_error")
        normal = h.agent_reply

        def reply(body: dict[str, Any]) -> Reply:
            if agent_slug(body) == "correctness" and "This is group 2 of" in pack_text(body):
                return failing
            return normal(body)

        monkeypatch.setattr(h, "agent_reply", reply)
        run_id = _analyse(h)
        run = _run(h, run_id)
        groups = [ReviewGroup.from_json(g) for g in run.config[GROUPS_KEY]]
        correctness = _rows(h, run_id)["correctness"]
        assert correctness.status is AgentRunStatus.PARTIAL
        assert correctness.error is not None
        assert correctness.error.startswith("group 2 failed: ")
        skipped = {s["path"]: s["reason"] for s in correctness.files_skipped}
        for path in groups[1].files:
            assert skipped[path] == "its review group failed"
            assert path not in correctness.files_examined

    def test_the_estimate_counts_groups(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, MIXED_BUDGET)
        with session_scope(h.sessions) as session:
            repo_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id
            save_review_effort(session, repo_id, "low")
            save_spending(session, 3.0, 0.0)
        run = _run(h, _analyse(h, approve=False))
        assert run.status is RunStatus.WAITING
        guess = run.config["estimate"]
        assert guess["groups"] == 6
        assert guess["grouping"] is True
        small = Harness(tmp_path / "small")
        with session_scope(small.sessions) as session:
            save_spending(session, 3.0, 0.0)
        one = _run(small, _analyse(small, approve=False)).config["estimate"]
        assert (one["groups"], one["grouping"]) == (1, False)

    def test_a_re_analysis_groups_only_what_it_reviews_again(self, tmp_path: Path) -> None:
        h = _harness(tmp_path)
        _analyse(h)
        h.push_new_commit()
        before = len(h.anthropic.requests)
        run_id = _analyse(h)
        run = _run(h, run_id)
        assert run.config.get("incremental")
        # Only api.py changed: it fits one pack, so the re-check is not grouped.
        assert run.config[GROUPS_KEY] == []
        for request in _reviews(h, before):
            assert "<review_group>" not in pack_text(request)


class TestGroupOutcomes:
    def test_every_group_failing_fails_the_agent(self, tmp_path: Path) -> None:
        h = _harness(
            tmp_path, agent_replies={"correctness": Reply.error(400, "invalid_request_error")}
        )
        rows = _rows(h, _analyse(h))
        correctness = rows["correctness"]
        assert correctness.status is AgentRunStatus.FAILED
        assert correctness.files_examined == []
        reasons = {s["path"]: s["reason"] for s in correctness.files_skipped}
        assert all(reasons[p] == "its review group failed" for p in REVIEWABLE)
        assert correctness.error is not None
        assert correctness.error.count("failed: ") == 4

    def test_every_group_declined_is_declined(self, tmp_path: Path) -> None:
        declined = Reply(blocks=[], stop_reason="refusal", stop_details={"type": "refusal"})
        h = _harness(tmp_path, agent_replies={"correctness": declined})
        correctness = _rows(h, _analyse(h))["correctness"]
        assert correctness.status is AgentRunStatus.REFUSED
        assert correctness.error is not None
        assert "group 1 was declined" in correctness.error

    def test_the_spending_cap_before_any_group_skips_the_agent(self, tmp_path: Path) -> None:
        h = _harness(tmp_path)
        run_id = _queue(h, approved=True, cost_cap=0.0)
        run_analysis(h.services, run_id)
        run = _run(h, run_id)
        # Over the cap from the start: the rules group, without asking anyone.
        assert run.config[GROUPING_KEY]["method"] == "rules"
        security = _rows(h, run_id)["security"]
        assert security.status is AgentRunStatus.SKIPPED
        assert security.selection_reason == f"not run: {CAP_REASON}"
        assert _reviews(h) == []

    def test_an_unusable_or_declined_grouping_keeps_the_rules(self, tmp_path: Path) -> None:
        for name, reply, reason in (
            ("shape", Reply.json({"other": []}), "the grouping answer was not usable"),
            ("declined", Reply(blocks=[], stop_reason="refusal"), "the model declined"),
        ):
            h = _harness(tmp_path / name, MIXED_BUDGET, grouping_reply=reply)
            run = _run(h, _analyse(h))
            assert run.config[GROUPING_KEY]["method"] == "rules"
            assert run.config[GROUPING_KEY]["reason"].startswith(reason)

    def test_the_cap_stops_later_group_plans(self, tmp_path: Path) -> None:
        costly_plan = Reply.json(
            {"summary": "Risky.", "risks": []}, output_tokens=400_000, cache_write=5000
        )
        h = _harness(tmp_path, effort="high", plan_reply=costly_plan)
        run = _run(h, _analyse(h, cost_cap=1.0))
        record = run.config[PLAN_KEY]
        assert record["written"] is True
        assert [p["written"] for p in record["groups"]] == [True, False, False, False]
        assert record["groups"][1]["reason"] == f"not written: {CAP_REASON}"
        assert plan_text(run.config, 1) is None
        assert plan_text(run.config, 9) is None

    def test_no_plan_written_in_any_group(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, effort="high", plan_reply=Reply.error(400, "invalid_request_error"))
        record = _run(h, _analyse(h)).config[PLAN_KEY]
        assert record["written"] is False
        assert record["reason"].startswith("the plan failed")
        assert len(record["groups"]) == 4

    def test_results_from_another_grouping_are_not_reused(self, tmp_path: Path) -> None:
        h = _harness(tmp_path)
        run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            row = session.scalars(
                select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "security")
            ).one()
            row.group_results = {**row.group_results, "key": "groups_full"}
            row.status = AgentRunStatus.RUNNING
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.status, run.stage = RunStatus.RUNNING, "plan"
        before = len(h.anthropic.requests)
        run_analysis(h.services, run_id)
        again = _reviews(h, before)
        assert sorted(_group_of(r) for r in again if agent_slug(r) == "security") == [1, 2, 3, 4]

    def test_an_agent_new_to_a_re_analysis_reviews_the_whole_pr_in_groups(
        self, tmp_path: Path
    ) -> None:
        h = _harness(tmp_path, triage_runs=())
        _analyse(h)
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            pr.agent_overrides = {"add": ["maintainability"], "remove": []}
        h.push_new_commit()
        before = len(h.anthropic.requests)
        run_id = _analyse(h)
        run = _run(h, run_id)
        assert run.config[GROUPS_KEY] == []
        assert len(run.config[FULL_GROUPS_KEY]) == 4
        again = _reviews(h, before)
        added = [_group_of(r) for r in again if agent_slug(r) == "maintainability"]
        assert sorted(added) == [1, 2, 3, 4]
        assert all(
            "<review_group>" not in pack_text(r) for r in again if agent_slug(r) == "security"
        )
        maintainability = _rows(h, run_id)["maintainability"]
        assert sorted(maintainability.files_examined) == REVIEWABLE


# --- partial results in later runs ----------------------------------------------------------


def _shown(request: dict[str, Any]) -> set[str]:
    """The files whose diff a review request showed."""
    pack = pack_text(request)
    start = pack.index("<diff>" + chr(10) + "Columns:")
    diff = pack[start : pack.index("</diff>", start)]
    return {
        line[4:].split(" (", 1)[0]
        for line in diff.splitlines()
        if line.startswith("### ") and " (" in line
    }


def _fail_group_two(h: Harness, monkeypatch: pytest.MonkeyPatch, slug: str) -> None:
    normal = h.agent_reply

    def reply(body: dict[str, Any]) -> Reply:
        if agent_slug(body) == slug and "This is group 2 of" in pack_text(body):
            return Reply.error(400, "invalid_request_error")
        return normal(body)

    monkeypatch.setattr(h, "agent_reply", reply)


class TestPartialResultsLater:
    def test_a_cross_check_keeps_a_partial_result_as_it_is(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = _harness(tmp_path)
        _fail_group_two(h, monkeypatch, "correctness")
        first = _analyse(h)
        monkeypatch.undo()
        groups = [ReviewGroup.from_json(g) for g in _run(h, first).config[GROUPS_KEY]]
        before = len(h.anthropic.requests)
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            second = queue_analysis(session, h.services, pr, cross_check=True).id
        run_analysis(h.services, second)

        # The diff is the same, so nothing is reviewed again: not the groups that failed either.
        assert _reviews(h, before) == []
        correctness = _rows(h, second)["correctness"]
        assert correctness.status is AgentRunStatus.PARTIAL
        assert correctness.carried_from_run_id == first
        assert correctness.error is not None
        assert correctness.error.startswith("group 2 failed: ")
        skipped = {s["path"]: s["reason"] for s in correctness.files_skipped}
        for path in groups[1].files:
            assert skipped[path] == "its review group failed"
        assert "still not reviewed" in correctness.selection_reason
        assert _rows(h, second)["security"].status is AgentRunStatus.DONE

    def test_a_re_analysis_resumes_only_what_was_not_reviewed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = _harness(tmp_path)
        _fail_group_two(h, monkeypatch, "correctness")
        first = _analyse(h)
        monkeypatch.undo()
        groups = [ReviewGroup.from_json(g) for g in _run(h, first).config[GROUPS_KEY]]
        missed = set(groups[1].files)
        others = sorted(p for i, g in enumerate(groups) if i != 1 for p in g.files)
        changed = next(p for p in others if p in BIG_PR and p not in missed)
        h.remote.checkout("feature")
        h.remote.write(changed, BIG_PR[changed] + "\n# more\n")
        sha = h.remote.commit("follow-up")
        h.remote.checkout("main")
        h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
        h.pull.head_sha = sha
        before = len(h.anthropic.requests)
        second = _analyse(h)

        shown: dict[str, set[str]] = {}
        for request in _reviews(h, before):
            slug = agent_slug(request)
            assert slug is not None
            shown.setdefault(slug, set()).update(_shown(request))
        # The agent that stopped part-way reviews the change and the files it never got to;
        # the agents that finished review only the change.
        assert shown["correctness"] == {changed} | missed
        assert shown["security"] == {changed}
        correctness = _rows(h, second)["correctness"]
        assert correctness.status is AgentRunStatus.DONE
        assert correctness.carried_from_run_id == first
        assert set(correctness.files_examined) == set(REVIEWABLE)
        assert "changed or not yet reviewed" in correctness.selection_reason
