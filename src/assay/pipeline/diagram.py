"""The flow diagram (PLAN.md section 5; Phase 4, step 6).

One call to the specialist model, on the shared (cached) context pack, returns a graph: nodes
for the parts of the flow (entry points, functions, components, data stores, events, external
services, config) and edges for how they connect (calls, reads, writes, emits, consumes).

The edges are the model's reading of the code, not static analysis, so code checks what it can:

- an added, modified or removed node must touch changed lines of the diff at one of its
  anchors; one that does not is shown as unchanged, with the claim kept as a note;
- anchors and edge evidence must point at files that exist (in the diff or at the head);
- edges must join nodes that exist; an edge without evidence is marked inferred (drawn
  dashed);
- at most 25 nodes, unique ids, no repeated edges.

Findings are attached to nodes when the PR is shown (attach_findings), by overlapping lines,
so they follow the findings' current state. A PR with no flow (a rename, docs, config only)
gets applicable false and the model's reason. A failure never fails the run.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from sqlalchemy import delete, select

from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, Diagram, Finding, FindingState
from assay.git.diff_parse import DiffFile, LineKind
from assay.llm.gateway import LlmError, LlmRequest, SharedSchema, SystemBlock
from assay.pipeline.budget import OVER_CAP, over_cap
from assay.pipeline.common import (
    PipelineError,
    SnapshotView,
    context_pack_for,
    load_run_view,
    local_mirror,
)
from assay.pipeline.incremental import reused_baseline
from assay.review.prompts import DIAGRAM, DIAGRAM_TASK, SHARED_PREAMBLE
from assay.review.schema import (
    CHANGE_STATUSES,
    DIAGRAM_SCHEMA,
    EDGE_KINDS,
    NODE_KINDS,
    SHARED_PACK_SCHEMA,
)
from assay.services import Services

MAX_NODES: Final = 25
MAX_EDGES: Final = 60
MAX_LOCATIONS: Final = 5
MAX_SPAN: Final = 2000
_SEVERITY_ORDER: Final = ("critical", "high", "medium", "low", "nit")

FileExists = Callable[[str], bool]


def _location(raw: object, files: dict[str, DiffFile], exists: FileExists) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    path = str(raw.get("path") or "").strip().lstrip("/")
    start, end = raw.get("start_line"), raw.get("end_line")
    if not path or not isinstance(start, int) or not isinstance(end, int):
        return None
    if start < 1 or end < start:
        return None
    if path not in files and not exists(path):
        return None
    return {"path": path, "start_line": start, "end_line": min(end, start + MAX_SPAN)}


def _locations(
    raws: object, files: dict[str, DiffFile], exists: FileExists
) -> tuple[list[dict[str, Any]], int]:
    """Valid locations (at most a few) and how many were dropped."""
    items = raws if isinstance(raws, list) else []
    kept: list[dict[str, Any]] = []
    for raw in items:
        location = _location(raw, files, exists)
        if location is not None and location not in kept and len(kept) < MAX_LOCATIONS:
            kept.append(location)
    return kept, len(items) - len(kept)


def touches_change(diff_file: DiffFile | None, location: dict[str, Any], status: str) -> bool:
    """Whether a location covers changed lines: old lines for removed code, new ones otherwise."""
    if diff_file is None:
        return False
    start, end = location["start_line"], location["end_line"]
    for hunk in diff_file.hunks:
        # The last new line passed: a removed line sits just after it in the new file.
        before = hunk.new_start - 1
        for line in hunk.lines:
            if status == "removed":
                if line.kind is LineKind.DELETE and line.old_no and start <= line.old_no <= end:
                    return True
            elif line.kind is LineKind.DELETE:
                if start <= before < end:
                    return True  # removed from between two lines of the span
            elif line.kind is LineKind.ADD and line.new_no and start <= line.new_no <= end:
                return True
            if line.new_no is not None:
                before = line.new_no
    return False


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: object, limit: int) -> str:
    return str(value or "").strip()[:limit]


def validate_graph(
    data: dict[str, Any], files: dict[str, DiffFile], exists: FileExists
) -> dict[str, Any]:
    """The graph the model drew, kept to what the code supports. See the module docstring."""
    dropped = {"nodes": 0, "edges": 0, "locations": 0, "statuses": 0}
    nodes: list[dict[str, Any]] = []
    raw_nodes = _list(data.get("nodes"))
    for raw in raw_nodes:
        node_id = _text(raw.get("id") if isinstance(raw, dict) else None, 64)
        if not node_id or len(nodes) >= MAX_NODES or any(n["id"] == node_id for n in nodes):
            dropped["nodes"] += 1
            continue
        anchors, lost = _locations(raw.get("anchors"), files, exists)
        dropped["locations"] += lost
        status = raw.get("status") if raw.get("status") in CHANGE_STATUSES else "unchanged"
        node: dict[str, Any] = {
            "id": node_id,
            "kind": raw.get("kind") if raw.get("kind") in NODE_KINDS else "function",
            "label": _text(raw.get("label"), 80) or node_id,
            "status": status,
            "description": _text(raw.get("description"), 500),
            "anchors": anchors,
        }
        if status != "unchanged" and not any(
            touches_change(files.get(a["path"]), a, status) for a in anchors
        ):
            node["status"] = "unchanged"
            node["claimed_status"] = status
            dropped["statuses"] += 1
        nodes.append(node)

    ids = {n["id"] for n in nodes}
    edges: list[dict[str, Any]] = []
    raw_edges = _list(data.get("edges"))
    for raw in raw_edges:
        if not isinstance(raw, dict):
            dropped["edges"] += 1
            continue
        source, target = _text(raw.get("from"), 64), _text(raw.get("to"), 64)
        kind = raw.get("kind") if raw.get("kind") in EDGE_KINDS else "calls"
        if (
            source not in ids
            or target not in ids
            or source == target
            or len(edges) >= MAX_EDGES
            or any((e["from"], e["to"], e["kind"]) == (source, target, kind) for e in edges)
        ):
            dropped["edges"] += 1
            continue
        evidence, lost = _locations(raw.get("evidence"), files, exists)
        dropped["locations"] += lost
        edges.append(
            {
                "from": source,
                "to": target,
                "kind": kind,
                "status": raw.get("status")
                if raw.get("status") in CHANGE_STATUSES
                else "unchanged",
                "evidence": evidence,
                # The model's inference, not something the code shows: drawn dashed.
                "inferred": not evidence,
            }
        )
    return {"nodes": nodes, "edges": edges, "dropped": dropped}


def attach_findings(graph: dict[str, Any], findings: list[Finding]) -> dict[str, Any]:
    """Each node's open findings, by overlapping lines at its anchors, worst first."""
    shown = [
        f
        for f in findings
        if f.state in (FindingState.OPEN, FindingState.CONVERTED)
        and f.path
        and f.start_line is not None
    ]
    nodes = []
    for node in graph.get("nodes", []):
        hits = [
            f
            for f in shown
            if any(
                a["path"] == f.path
                and a["start_line"] <= (f.end_line or f.start_line or 0)
                and (f.start_line or 0) <= a["end_line"]
                for a in node.get("anchors", [])
            )
        ]
        hits.sort(key=lambda f: _SEVERITY_ORDER.index(f.severity.value))
        nodes.append(
            {
                **node,
                "findings": [
                    {"id": f.id, "severity": f.severity.value, "title": f.title} for f in hits
                ],
            }
        )
    return {**graph, "nodes": nodes}


def stage_diagram(services: Services, run_id: int) -> None:
    """Draw the flow. Never fails the run: a review is complete without a diagram."""
    with services.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        if run is None or run.snapshot_id is None:
            raise PipelineError(f"analysis run {run_id} has no snapshot")
        view = load_run_view(session, run)
        baseline_id = reused_baseline(run.config)
        earlier = (
            session.scalar(select(Diagram).where(Diagram.run_id == baseline_id))
            if baseline_id is not None
            else None
        )
    diagram = Diagram(run_id=run_id)
    if earlier is not None:
        # A cross-check reviews the same diff: the flow is the one drawn before.
        diagram.applicable = earlier.applicable
        diagram.reason = earlier.reason
        diagram.graph = dict(earlier.graph)
        diagram.error = earlier.error
    elif over_cap(services, run_id):
        diagram.error = f"skipped: {OVER_CAP}"
    else:
        _draw(services, run_id, view, diagram)
    with session_scope(services.sessions) as session:
        session.execute(delete(Diagram).where(Diagram.run_id == run_id))
        session.add(diagram)


def _draw(services: Services, run_id: int, view: SnapshotView, diagram: Diagram) -> None:
    pack = context_pack_for(services, view)
    request = LlmRequest(
        purpose="diagram",
        model=services.model("specialist", view.repo_id),
        system=[
            SystemBlock(SHARED_PREAMBLE + "\n" + pack.text, cache=True),
            SystemBlock(DIAGRAM),
        ],
        user=DIAGRAM_TASK,
        schema=DIAGRAM_SCHEMA,
        shared_schema=SharedSchema("diagram", SHARED_PACK_SCHEMA),
        max_tokens=16000,
        effort="medium",
        run_id=run_id,
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        diagram.error = str(exc)
        return
    if result.refused or result.data is None:
        diagram.error = "the model declined to draw this PR"
        return
    data = result.data
    if not data.get("applicable", True):
        diagram.applicable = False
        diagram.reason = _text(data.get("reason"), 500) or "no flow to draw"
        return
    mirror = local_mirror(services, view)
    known: dict[str, bool] = {}

    def exists(path: str) -> bool:
        if path not in known:
            known[path] = mirror.blob_sha(view.head_sha, path) is not None
        return known[path]

    graph = validate_graph(data, view.files_by_path, exists)
    if not graph["nodes"]:
        diagram.applicable = False
        diagram.reason = "nothing in the drawing could be tied to the code"
    diagram.graph = graph
