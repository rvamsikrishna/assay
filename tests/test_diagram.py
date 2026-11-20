from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, Diagram, RunStatus
from assay.git.diff_parse import parse_diff
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.budget import OVER_CAP
from assay.pipeline.diagram import (
    MAX_LOCATIONS,
    MAX_NODES,
    MAX_SPAN,
    touches_change,
    validate_graph,
)
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness
from tests.llm_fake import Reply

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"

DIFF = b"""diff --git a/a.py b/a.py
index 1111111..2222222 100644
--- a/a.py
+++ b/a.py
@@ -1,5 +1,5 @@
 one
-two
+TWO
 three
-four
 five
+six
"""


def _files() -> dict[str, Any]:
    return {f.path: f for f in parse_diff(DIFF)}


def _node(node_id: str, status: str = "unchanged", **values: Any) -> dict[str, Any]:
    return {
        "id": node_id,
        "kind": "function",
        "label": node_id,
        "status": status,
        "description": "",
        "anchors": [],
        **values,
    }


def _at(path: str, start: int, end: int) -> dict[str, Any]:
    return {"path": path, "start_line": start, "end_line": end}


class TestTouchesChange:
    def test_added_modified_and_removed(self) -> None:
        diff = _files()["a.py"]
        assert touches_change(diff, _at("a.py", 2, 2), "modified")
        assert touches_change(diff, _at("a.py", 5, 5), "added")
        assert not touches_change(diff, _at("a.py", 1, 1), "added")
        assert touches_change(diff, _at("a.py", 4, 4), "removed")  # old line "four"
        assert not touches_change(diff, _at("a.py", 1, 1), "removed")
        assert not touches_change(None, _at("a.py", 1, 9), "added")

    def test_lines_removed_inside_a_span(self) -> None:
        removed_only = parse_diff(
            b"diff --git a/b.py b/b.py\nindex 1..2 100644\n--- a/b.py\n+++ b/b.py\n"
            b"@@ -3,3 +3,2 @@\n x\n-y\n z\n"
        )[0]
        assert touches_change(removed_only, _at("b.py", 1, 10), "modified")


class TestValidate:
    def _check(self, data: dict[str, Any], exists: set[str] | None = None) -> dict[str, Any]:
        known = exists or set()
        return validate_graph(data, _files(), lambda path: path in known)

    def test_claims_are_checked_against_the_diff(self) -> None:
        graph = self._check(
            {
                "nodes": [
                    _node("a", "modified", anchors=[_at("a.py", 2, 3)]),
                    _node("b", "added", anchors=[_at("a.py", 1, 1)]),
                    _node("c", kind="stranger", anchors=[_at("lib.py", 1, 2)]),
                    _node("a"),
                    {"label": "no id"},
                ],
                "edges": [
                    {
                        "from": "a",
                        "to": "c",
                        "kind": "calls",
                        "status": "added",
                        "evidence": [_at("a.py", 2, 2)],
                    },
                    {"from": "a", "to": "c", "kind": "calls", "status": "added", "evidence": []},
                    {"from": "b", "to": "c", "kind": "teleports", "status": "?", "evidence": []},
                    {"from": "a", "to": "a", "kind": "calls"},
                    {"from": "a", "to": "zzz", "kind": "calls"},
                    "not an edge",
                ],
            },
            exists={"lib.py"},
        )
        nodes = {n["id"]: n for n in graph["nodes"]}
        assert list(nodes) == ["a", "b", "c"]
        assert nodes["a"]["status"] == "modified"
        assert (nodes["b"]["status"], nodes["b"]["claimed_status"]) == ("unchanged", "added")
        assert nodes["c"]["kind"] == "function"
        assert nodes["c"]["anchors"] == [_at("lib.py", 1, 2)]  # a file outside the diff
        assert [(e["from"], e["to"], e["kind"], e["inferred"]) for e in graph["edges"]] == [
            ("a", "c", "calls", False),
            ("b", "c", "calls", True),
        ]
        assert graph["edges"][1]["status"] == "unchanged"
        assert graph["dropped"] == {"nodes": 2, "edges": 4, "locations": 0, "statuses": 1}

    def test_locations(self) -> None:
        graph = self._check(
            {
                "nodes": [
                    _node(
                        "a",
                        anchors=[
                            _at("missing.py", 1, 1),
                            {"path": "a.py", "start_line": "1", "end_line": 2},
                            _at("a.py", 0, 1),
                            _at("a.py", 5, 4),
                            "x",
                            _at("/a.py", 1, 99999),
                            _at("a.py", 1, 99999),
                            *[_at("a.py", n, n) for n in range(10, 20)],
                        ],
                    )
                ]
            }
        )
        anchors = graph["nodes"][0]["anchors"]
        assert anchors[0] == _at("a.py", 1, 1 + MAX_SPAN)
        assert len(anchors) == MAX_LOCATIONS

    def test_node_cap_and_missing_lists(self) -> None:
        graph = self._check(
            {"nodes": [_node(f"n{i}") for i in range(MAX_NODES + 5)], "edges": None}
        )
        assert len(graph["nodes"]) == MAX_NODES
        assert graph["dropped"]["nodes"] == 5
        assert self._check({})["nodes"] == []


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _diagram(h: Harness, run_id: int) -> Diagram:
    with h.sessions() as session:
        diagram = session.scalar(select(Diagram).where(Diagram.run_id == run_id))
        assert diagram is not None
        session.expunge(diagram)
        return diagram


class TestInTheAnalysis:
    def test_drawn_checked_and_shown_with_findings(self, h: Harness) -> None:
        run_id = _analyse(h)
        diagram = _diagram(h, run_id)
        assert (diagram.applicable, diagram.error) == (True, None)
        nodes = {n["id"]: n for n in diagram.graph["nodes"]}
        assert nodes["list_orders"]["status"] == "modified"
        assert nodes["count"]["status"] == "added"
        assert (nodes["ghost"]["status"], nodes["ghost"]["claimed_status"]) == (
            "unchanged",
            "added",
        )
        assert [(e["from"], e["to"], e["inferred"]) for e in diagram.graph["edges"]] == [
            ("list_orders", "orders", False),
            ("count", "orders", True),
        ]
        assert diagram.graph["dropped"]["edges"] == 1

        config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
        client = TestClient(
            create_app(h.services, config, static_dir=None),
            headers={"x-assay-token": TOKEN, "origin": ORIGIN},
        )
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            pr_id = run.pr_id
        shown = client.get(f"/api/prs/{pr_id}").json()["diagram"]
        by_id = {n["id"]: n for n in shown["nodes"]}
        severities = [f["severity"] for f in by_id["list_orders"]["findings"]]
        assert severities
        assert severities == sorted(
            severities, key=["critical", "high", "medium", "low", "nit"].index
        )
        assert by_id["orders"]["findings"] == []

    def test_no_flow_to_draw(self, h: Harness) -> None:
        h.scenario.diagram_reply = Reply.json(
            {"applicable": False, "reason": "A rename only.", "nodes": [], "edges": []}
        )
        diagram = _diagram(h, _analyse(h))
        assert (diagram.applicable, diagram.reason, diagram.graph) == (False, "A rename only.", {})

    def test_nothing_tied_to_the_code(self, h: Harness) -> None:
        h.scenario.diagram_reply = Reply.json(
            {"applicable": True, "reason": "", "nodes": [{"label": "no id"}], "edges": []}
        )
        diagram = _diagram(h, _analyse(h))
        assert diagram.applicable is False
        assert diagram.reason == "nothing in the drawing could be tied to the code"

    @pytest.mark.parametrize(
        ("reply", "error"),
        [
            (Reply.error(500, "api_error"), "diagram:"),
            (
                Reply(
                    blocks=[],
                    stop_reason="refusal",
                    stop_details={"type": "refusal", "category": "cyber"},
                ),
                "the model declined to draw this PR",
            ),
        ],
    )
    def test_failures_do_not_fail_the_run(self, h: Harness, reply: Reply, error: str) -> None:
        h.scenario.diagram_reply = reply
        run_id = _analyse(h)
        diagram = _diagram(h, run_id)
        assert diagram.error is not None
        assert diagram.error.startswith(error)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.status is RunStatus.DONE

    def test_over_the_spending_cap(self, h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        from assay.pipeline import diagram as diagram_module  # noqa: PLC0415 - patched here

        monkeypatch.setattr(diagram_module, "over_cap", lambda _services, _run_id: True)
        diagram = _diagram(h, _analyse(h))
        assert diagram.error == f"skipped: {OVER_CAP}"
