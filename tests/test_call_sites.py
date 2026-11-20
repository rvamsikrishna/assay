"""Phase 3 step 3: call sites of changed symbols in the context pack."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from assay.analysis.call_sites import (
    HITS_PER_SYMBOL,
    MAX_RENDERED_CHARS,
    TOO_COMMON,
    changed_symbols,
    definition_name,
    find_call_sites,
    render,
)
from assay.analysis.context_pack import PrDescription, build_context_pack
from assay.db.engine import session_scope
from assay.db.models import PrSnapshot
from assay.git.diff_parse import parse_diff
from assay.git.mirror import GrepHit, Mirror, MirrorError
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from tests.gitutil import WorkRepo
from tests.harness import Harness, Scenario


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("def list_orders(request):", "list_orders"),
        ("    async def fetch_all(self):", "fetch_all"),
        ("class OrderService(Base):", "OrderService"),
        ("  def self.build(attrs)", "build"),
        ("export async function loadOrders() {", "loadOrders"),
        ("export const parseSort = (raw: string): Sort => {", "parseSort"),
        ("const handlerFor = async function () {", "handlerFor"),
        ("export interface OrderRow {", "OrderRow"),
        ("func (s *Server) ListOrders(w http.ResponseWriter) {", "ListOrders"),
        ("pub async fn list_orders(db: &Db) -> Vec<Order> {", "list_orders"),
        ("    override suspend fun loadAll(): List<Order> {", "loadAll"),
        ("    public static List<Order> findAll(int limit) {", "findAll"),
        ("type Order struct {", "Order"),
        ("return list_orders(request)", None),
        ("const limit = 10;", None),
        ("type = 'x'", None),
    ],
)
def test_definition_name(line: str, name: str | None) -> None:
    assert definition_name(line) == name


HEAD = {
    "app/orders.py": [
        "import db",
        "",
        "",
        "class Orders:",
        "    def list_orders(self, request):",
        "        sort = request.args['sort']",
        "        return db.run(sort)",
        "",
        "    def get(self):",
        "        return 1",
        "",
        "",
        "def main():",
        "    return 2",
    ],
}

DIFF = (
    "diff --git a/app/orders.py b/app/orders.py\n--- a/app/orders.py\n+++ b/app/orders.py\n"
    "@@ -5,2 +5,3 @@ class Orders:\n"
    "     def list_orders(self, request):\n"
    "-        return db.run()\n"
    "+        sort = request.args['sort']\n"
    "+        return db.run(sort)\n"
    "@@ -8,2 +9,2 @@\n"
    "     def get(self):\n"
    "-        return 0\n"
    "+        return 1\n"
    "@@ -12,2 +13,2 @@\n"
    " def main():\n"
    "-    return 1\n"
    "+    return 2\n"
    "diff --git a/tests/test_orders.py b/tests/test_orders.py\n--- a/tests/test_orders.py\n"
    "+++ b/tests/test_orders.py\n@@ -1 +1 @@\n-def test_a(): pass\n+def test_b(): pass\n"
    "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
    "@@ -1 +1 @@\n-class Words\n+class Prose\n"
)


class TestChangedSymbols:
    def test_enclosing_functions_and_their_classes(self) -> None:
        symbols = changed_symbols(parse_diff(DIFF), HEAD.get)
        # Common names (get, main), test files and prose are left out.
        assert [(s.name, s.path) for s in symbols] == [
            ("list_orders", "app/orders.py"),
        ]

    def test_added_and_removed_definitions(self) -> None:
        diff = (
            "diff --git a/svc.py b/svc.py\n--- a/svc.py\n+++ b/svc.py\n@@ -1,2 +1,2 @@\n"
            "-def charge_card(amount):\n+def charge_card(amount, currency):\n"
            "     return amount\n"
            "@@ -10 +10,2 @@\n-def old_refund(): pass\n+def refund_payment():\n+    pass\n"
        )
        head = (
            ["def charge_card(amount, currency):", "    return amount"]
            + [""] * 7
            + [
                "def refund_payment():",
                "    pass",
            ]
        )
        names = [s.name for s in changed_symbols(parse_diff(diff), {"svc.py": head}.get)]
        assert names == ["charge_card", "old_refund", "refund_payment"]

    def test_deleted_file_names_its_definitions(self) -> None:
        diff = (
            "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n"
            "+++ /dev/null\n@@ -1,2 +0,0 @@\n-def vanished_helper():\n-    pass\n"
        )
        assert [s.name for s in changed_symbols(parse_diff(diff), lambda _p: None)] == [
            "vanished_helper"
        ]


def _hit(path: str, line: int, text: str) -> GrepHit:
    return GrepHit(path, line, text)


class TestFindCallSites:
    def test_references_outside_the_diff(self) -> None:
        hits = [
            _hit("app/orders.py", 5, "    def list_orders(self, request):"),
            _hit("app/orders.py", 6, "        sort = request.args['sort']  # list_orders"),
            _hit("app/routes.py", 1, "from app.orders import list_orders"),
            _hit("app/routes.py", 9, "    return Orders().list_orders(req)"),
            _hit("dist/bundle.js", 3, "list_orders()"),
            _hit(".env", 1, "list_orders=1"),
        ]
        found = find_call_sites(parse_diff(DIFF), HEAD.get, lambda _name: hits)
        assert found == [
            {
                "symbol": "list_orders",
                "defined_in": "app/orders.py",
                "total": 2,
                "too_common": False,
                # Real uses first, then imports.
                "hits": [
                    {
                        "path": "app/routes.py",
                        "line": 9,
                        "text": "return Orders().list_orders(req)",
                    },
                    {
                        "path": "app/routes.py",
                        "line": 1,
                        "text": "from app.orders import list_orders",
                    },
                ],
            }
        ]

    def test_caps_and_common_names(self) -> None:
        many = [_hit(f"m{i:03}.py", 1, "list_orders()") for i in range(TOO_COMMON + 1)]
        (common,) = find_call_sites(parse_diff(DIFF), HEAD.get, lambda _name: many)
        assert (common["total"], common["too_common"], common["hits"]) == (TOO_COMMON + 1, True, [])
        some = many[: HITS_PER_SYMBOL + 2]
        (capped,) = find_call_sites(parse_diff(DIFF), HEAD.get, lambda _name: some)
        assert (capped["total"], len(capped["hits"])) == (HITS_PER_SYMBOL + 2, HITS_PER_SYMBOL)

    def test_a_failed_search_skips_the_symbol(self) -> None:
        def broken(_name: str) -> list[GrepHit]:
            raise MirrorError("bad pattern")

        assert find_call_sites(parse_diff(DIFF), HEAD.get, broken) == []


class TestRender:
    def test_the_three_kinds_of_entry(self) -> None:
        text = render(
            [
                {
                    "symbol": "list_orders",
                    "defined_in": "a.py",
                    "total": 3,
                    "too_common": False,
                    "hits": [{"path": "r.py", "line": 9, "text": "list_orders(x)"}],
                },
                {
                    "symbol": "lonely",
                    "defined_in": "a.py",
                    "total": 0,
                    "too_common": False,
                    "hits": [],
                },
                {
                    "symbol": "value",
                    "defined_in": "b.py",
                    "total": 90,
                    "too_common": True,
                    "hits": [],
                },
            ]
        )
        assert (
            "### list_orders (changed in a.py): 3 reference(s), first 1 shown\n"
            "r.py:9: list_orders(x)" in text
        )
        assert "### lonely (changed in a.py): no references outside the diff" in text
        assert "### value (changed in b.py): 90 references; too common to list" in text

    def test_size_limit(self) -> None:
        entry = {
            "symbol": "s",
            "defined_in": "a.py",
            "total": 1,
            "too_common": False,
            "hits": [{"path": "r.py", "line": 1, "text": "x" * 190}],
        }
        text = render([entry] * 500)
        assert len(text) <= MAX_RENDERED_CHARS + 200
        assert text.endswith("(more symbols left out: over the size limit for this section)")


def test_grep_whole_words(tmp_path: Path) -> None:
    work = WorkRepo(tmp_path / "work")
    work.write("a.py", "list_orders()\nlist_orders_v2()\nmy_list_orders()\n")
    head = work.commit()
    mirror = Mirror(tmp_path / "m.git", str(work.path))
    mirror.ensure()
    from assay.git.runner import run_git  # noqa: PLC0415

    run_git(["fetch", "--quiet", str(work.path), "+refs/heads/*:refs/heads/*"], git_dir=mirror.path)
    hits, _ = mirror.grep(head, "list_orders", word=True)
    assert [h.line for h in hits] == [1]
    assert len(mirror.grep(head, "list_orders")[0]) == 3


ROUTES = "from api import list_orders\n\n\ndef orders(request):\n    return list_orders(request)\n"


class TestInThePipeline:
    def test_callers_reach_the_agents_and_the_api(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(base_files={"routes.py": ROUTES}))
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
        run_analysis(h.services, run_id)

        with h.sessions() as session:
            snapshot = session.scalar(select(PrSnapshot))
            assert snapshot is not None
            sites = {s["symbol"]: s for s in snapshot.signals["call_sites"]}
        assert sites["list_orders"]["hits"] == [
            {"path": "routes.py", "line": 5, "text": "return list_orders(request)"},
            {"path": "routes.py", "line": 1, "text": "from api import list_orders"},
        ]
        assert sites["count_orders"]["total"] == 0

        pack = h.agent_requests()["security"]["system"][0]["text"]
        assert "<call_sites>" in pack
        assert "routes.py:5: return list_orders(request)" in pack
        assert "### count_orders (changed in api.py): no references outside the diff" in pack
        # Every agent and the verifier get the same pack, so the cache still holds.
        assert {r["system"][0]["text"] for r in h.agent_requests().values()} == {pack}

    def test_no_section_without_changed_symbols(self) -> None:
        pack = build_context_pack(PrDescription("t", "", "a", "m", "f", "o/r"), [], lambda _p: None)
        assert "<call_sites>" not in pack.text
