import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { anchorLabel, kindLabel, layoutDiagram, NODE_HEIGHT, NODE_WIDTH, nodeHeight, worstSeverity } from "../lib/diagram";
import { toFlow } from "../lib/flow";
import { makeProbeResult, makeProbeRun } from "../test-fixtures";
import type { DiagramEdge, DiagramNode, DiagramView } from "../types";
import { DiagramTab } from "./DiagramTab";

function node(id: string, overrides: Partial<DiagramNode> = {}): DiagramNode {
  return {
    id,
    kind: "function",
    label: id,
    status: "unchanged",
    description: `${id} does things`,
    anchors: [{ path: "api.py", start_line: 4, end_line: 7 }],
    findings: [],
    ...overrides,
  };
}

const EDGES: DiagramEdge[] = [
  { from: "route", to: "query", kind: "calls", status: "added", evidence: [{ path: "api.py", start_line: 5, end_line: 5 }], inferred: false },
  { from: "query", to: "table", kind: "reads", status: "unchanged", evidence: [], inferred: true },
];

const DIAGRAM: DiagramView = {
  applicable: true,
  reason: "",
  error: null,
  nodes: [
    node("route", { kind: "entry_point", status: "modified" }),
    node("query", {
      status: "added",
      findings: [
        { id: 2, severity: "medium", title: "Slow" },
        { id: 1, severity: "high", title: "Injectable" },
      ],
    }),
    node("table", { kind: "data_store", anchors: [] }),
    node("old", { status: "removed", anchors: [{ path: "old.py", start_line: 3, end_line: 3 }] }),
  ],
  edges: EDGES,
  dropped: { statuses: 1 },
};

beforeAll(() => {
  // React Flow measures its container; jsdom has no layout engine.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe = vi.fn();
      unobserve = vi.fn();
      disconnect = vi.fn();
    },
  );
});

describe("diagram helpers", () => {
  it("lays the flow out left to right", () => {
    const placed = new Map(layoutDiagram(DIAGRAM.nodes, EDGES).map((p) => [p.id, p]));
    const x = (id: string): number => placed.get(id)?.x ?? Number.NaN;
    expect(x("route")).toBeLessThan(x("query"));
    expect(x("query") - x("route")).toBeGreaterThanOrEqual(NODE_WIDTH);
    expect(x("query")).toBeLessThan(x("table"));
  });

  it("leaves room for a card whose long label wraps", () => {
    const long = node("generator", {
      label: "PasswordResetTokenGenerator",
      anchors: [{ path: "django/contrib/auth/tokens.py", start_line: 152, end_line: 157 }],
      findings: [{ id: 1, severity: "medium", title: "Static keystream" }],
    });
    // A one-line label keeps about the usual height; a wrapped one gets a line more.
    expect(nodeHeight(node("x"))).toBeLessThan(NODE_HEIGHT + 10);
    expect(nodeHeight(long)).toBeGreaterThan(nodeHeight(node("x")) + 15);

    // Two callers of one function share a column; the taller one must not reach the other.
    const nodes = [long, node("view", { label: "PasswordResetConfirmView.get_user" }), node("table")];
    const edges: DiagramEdge[] = [
      { from: "generator", to: "table", kind: "reads", status: "unchanged", evidence: [], inferred: false },
      { from: "view", to: "table", kind: "reads", status: "unchanged", evidence: [], inferred: false },
    ];
    const placed = layoutDiagram(nodes, edges);
    const [first, second] = placed.filter((p) => p.id !== "table").sort((a, b) => a.y - b.y);
    if (!first || !second) throw new Error("both callers should be placed");
    expect(first.x).toBe(second.x);
    expect(first.y + first.height).toBeLessThanOrEqual(second.y);
  });

  it("names, places and ranks", () => {
    const query = DIAGRAM.nodes.find((n) => n.id === "query");
    if (!query) throw new Error("fixture has no query node");
    expect(worstSeverity(query)).toBe("high");
    expect(worstSeverity(node("x"))).toBeNull();
    expect(anchorLabel(node("x"))).toBe("api.py:4-7");
    expect(anchorLabel(node("x", { anchors: [{ path: "a.py", start_line: 2, end_line: 2 }] }))).toBe("a.py:2");
    expect(anchorLabel(node("x", { anchors: [] }))).toBeNull();
    expect(kindLabel("external_service")).toBe("external service");
  });

  it("draws inferred edges dashed", () => {
    const flow = toFlow(DIAGRAM);
    expect(flow.nodes.map((n) => n.id)).toEqual(["route", "query", "table", "old"]);
    const [shown, inferred] = flow.edges;
    expect(shown?.label).toBe("calls");
    expect(shown?.style).toBeUndefined();
    expect(inferred?.label).toBe("reads (inferred)");
    expect(inferred?.style).toEqual({ strokeDasharray: "6 4" });
    expect(inferred?.className).toContain("flow-inferred");
  });
});

describe("DiagramTab", () => {
  it("draws the graph and opens a part's code from the list", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    render(<DiagramTab diagram={DIAGRAM} onOpen={open} />);
    expect(screen.getByTestId("diagram-canvas")).toBeInTheDocument();
    expect(screen.getByText(/1 part\(s\) said to change are shown as unchanged/)).toBeInTheDocument();
    expect(await screen.findByTestId("flow-node-query")).toHaveTextContent("2 high");
    await user.click(screen.getByText("The same as a list"));
    await user.click(screen.getByRole("button", { name: "route" }));
    expect(open).toHaveBeenCalledWith({ path: "api.py", start_line: 4, end_line: 7 }, "RIGHT");
    await user.click(screen.getByRole("button", { name: "old" }));
    expect(open).toHaveBeenLastCalledWith({ path: "old.py", start_line: 3, end_line: 3 }, "LEFT");
    expect(screen.queryByRole("button", { name: "table" })).toBeNull();
    expect(screen.getByText("query reads table (inferred)")).toBeInTheDocument();
  });

  it("selects a part on the canvas, then opens its code or asks about it", async () => {
    const open = vi.fn();
    const ask = vi.fn();
    render(<DiagramTab diagram={DIAGRAM} onOpen={open} onAsk={ask} />);
    const panel = screen.getByTestId("diagram-selected");
    expect(panel).toHaveTextContent("Click a part of the diagram.");
    // A click alone: jsdom cannot run the pan-and-zoom handler a full mouse press reaches.
    fireEvent.click(await screen.findByTestId("flow-node-route"));
    expect(open).not.toHaveBeenCalled();
    expect(panel).toHaveTextContent("route");
    fireEvent.click(within(panel).getByRole("button", { name: "Open code" }));
    expect(open).toHaveBeenCalledWith({ path: "api.py", start_line: 4, end_line: 7 }, "RIGHT");
    fireEvent.click(within(panel).getByRole("button", { name: "Ask about it" }));
    expect(ask).toHaveBeenCalledWith({ path: "api.py", start_line: 4, end_line: 7 });
  });

  it("says why there is no drawing", () => {
    const { rerender } = render(<DiagramTab diagram={null} onOpen={vi.fn()} />);
    expect(screen.getByText("No diagram for this analysis. Re-analyse to draw one.")).toBeInTheDocument();
    rerender(<DiagramTab diagram={{ ...DIAGRAM, error: "skipped: over the cap" }} onOpen={vi.fn()} />);
    expect(screen.getByText("No diagram: skipped: over the cap")).toBeInTheDocument();
    rerender(<DiagramTab diagram={{ ...DIAGRAM, applicable: false, reason: "A rename only.", nodes: [] }} onOpen={vi.fn()} />);
    expect(screen.getByText("No flow to draw: A rename only..")).toBeInTheDocument();
    rerender(<DiagramTab diagram={{ ...DIAGRAM, applicable: false, reason: "", nodes: [] }} onOpen={vi.fn()} />);
    expect(screen.getByText("No flow to draw: nothing to show.")).toBeInTheDocument();
  });

  it("follows a probe run over the diagram", async () => {
    const user = userEvent.setup();
    const onStep = vi.fn();
    const onBack = vi.fn();
    const onClose = vi.fn();
    const steps = [
      { kind: "call" as const, path: "api.py", line: 4, function: "route", depth: 0, values: { request: "<req>" } },
      { kind: "call" as const, path: "lib/util.py", line: 1, function: "util", depth: 1, values: {} },
      { kind: "return" as const, path: "lib/util.py", line: 2, function: "util", depth: 1, values: {}, value: "1" },
      { kind: "line" as const, path: "api.py", line: 5, function: "route", depth: 0, values: { sort: "'id'" } },
    ];
    const run = makeProbeRun({
      result: makeProbeResult({ trace: { steps, truncated: false, collapsed: [] }, has_trace: true, calls: [{ stub: "table", call: "table.select()" }] }),
    });
    render(
      <DiagramTab diagram={DIAGRAM} onOpen={vi.fn()} replay={{ run, step: 1, onStep, onBack, onClose }} />,
    );
    const bar = screen.getByRole("region", { name: "Probe replay" });
    expect(within(bar).getByText("Step 2 of 4: util()")).toBeInTheDocument();
    expect(within(bar).getByText("In code outside the diagram")).toBeInTheDocument();
    expect(within(bar).getByText("Also reached, outside the diagram: util (lib/util.py:1)")).toBeInTheDocument();
    const route = await screen.findByTestId("flow-node-route");
    expect(route).toHaveClass("flow-replay-now"); // util runs inside it
    expect(route).toHaveTextContent("1");
    expect(screen.getByTestId("flow-node-old")).toHaveClass("flow-replay-idle");
    expect(screen.getByTestId("flow-node-table")).toHaveTextContent("stubbed: table.select()");
    await user.click(within(bar).getByRole("button", { name: "Next" }));
    expect(onStep).toHaveBeenCalledWith(2);
    await user.click(within(bar).getByRole("button", { name: "Next call" }));
    expect(onStep).toHaveBeenLastCalledWith(2);
    await user.click(within(bar).getByRole("button", { name: "Back to the code" }));
    expect(onBack).toHaveBeenCalled();
    await user.click(within(bar).getByRole("button", { name: "Stop following" }));
    expect(onClose).toHaveBeenCalled();
  });
});
