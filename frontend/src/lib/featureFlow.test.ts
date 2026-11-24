import { describe, expect, it } from "vitest";

import { hasDrawing, joinFlow, LANE_HEADER, nodeKey, shownNodes } from "./featureFlow";
import type { DiagramNode, DiagramView, FeatureDiagram } from "../types";

function node(id: string, overrides: Partial<DiagramNode> = {}): DiagramNode {
  return {
    id,
    kind: "function",
    label: id,
    status: "modified",
    description: "",
    anchors: [{ path: "a.py", start_line: 1, end_line: 2 }],
    findings: [],
    ...overrides,
  };
}

function view(nodes: DiagramNode[]): DiagramView {
  return {
    applicable: true,
    reason: "",
    error: null,
    nodes,
    edges: [{ from: nodes[0]?.id ?? "", to: nodes[1]?.id ?? "", kind: "calls", status: "added", evidence: [], inferred: true }],
    dropped: {},
  };
}

const DIAGRAM: FeatureDiagram = {
  lanes: [
    { pr_id: 1, label: "acme/api#1", repo: "acme/api", diagram: view([node("route"), node("store", { status: "unchanged" })]) },
    { pr_id: 2, label: "acme/web#2", repo: "acme/web", diagram: view([node("route"), node("cache", { status: "unchanged" })]) },
    { pr_id: 3, label: "acme/docs#3", repo: "acme/docs", diagram: null },
  ],
  links: [
    { from_pr_id: 2, from_node: "route", to_pr_id: 1, to_node: "route", kind: "calls", what: "POST /refunds", finding: null },
    {
      from_pr_id: 2,
      from_node: "cache",
      to_pr_id: 1,
      to_node: "store",
      kind: "mismatch",
      what: "Key renamed",
      finding: { id: 9, severity: "high", title: "Key renamed" },
    },
  ],
};

describe("joinFlow", () => {
  it("draws a band per PR, stacked, with the same ids kept apart", () => {
    const flow = joinFlow(DIAGRAM, false);
    const lanes = flow.nodes.filter((n) => n.type === "lane");
    expect(lanes.map((n) => n.id)).toEqual(["lane:1", "lane:2", "lane:3"]);
    const tops = lanes.map((n) => n.position.y);
    expect(tops[0]).toBe(0);
    expect(tops[1]).toBeGreaterThan(tops[0] ?? 0);
    expect(tops[2]).toBeGreaterThan(tops[1] ?? 0);
    // One width for every band.
    expect(new Set(lanes.map((n) => n.style?.width)).size).toBe(1);
    const cards = flow.nodes.filter((n) => n.type === "card").map((n) => n.id);
    expect(cards).toEqual([nodeKey(1, "route"), nodeKey(1, "store"), nodeKey(2, "route"), nodeKey(2, "cache")]);
    const webRoute = flow.nodes.find((n) => n.id === "2:route");
    expect(webRoute?.position.y).toBeGreaterThanOrEqual((tops[1] ?? 0) + LANE_HEADER);
    expect(lanes[2]?.data).toEqual({ label: "acme/docs#3", empty: "No diagram for this PR.", hidden: 0 });
    expect(flow.hidden).toBe(0);
  });

  it("joins the bands, a mismatch drawn apart", () => {
    const flow = joinFlow(DIAGRAM, false);
    const between = flow.edges.filter((e) => e.id.startsWith("link-"));
    expect(between.map((e) => [e.source, e.target, e.label])).toEqual([
      ["2:route", "1:route", "calls: POST /refunds"],
      ["2:cache", "1:store", "mismatch: Key renamed"],
    ]);
    expect(between[0]?.className).toContain("flow-edge-cross");
    // The web band is below the API band: its lines go up, out of the top and into the bottom.
    expect([between[0]?.sourceHandle, between[0]?.targetHandle]).toEqual(["top-out", "bottom-in"]);
    const down = joinFlow({ ...DIAGRAM, links: [{ from_pr_id: 1, from_node: "route", to_pr_id: 2, to_node: "route", kind: "calls", what: "", finding: null }] }, false);
    expect(down.edges.find((e) => e.id === "link-0")?.sourceHandle).toBe("bottom-out");
    expect(between[1]?.className).toContain("flow-edge-mismatch");
    expect(between[1]?.style).toEqual({ strokeDasharray: "4 4" });
    expect(between[1]?.data).toEqual({ link: 1 });
    // The edges inside a band keep the band's ids.
    expect(flow.edges.find((e) => e.id.startsWith("1:"))?.source).toBe("1:route");
  });

  it("shows only what changed, what has findings and where a line ends", () => {
    const quiet: FeatureDiagram = {
      lanes: [
        {
          pr_id: 1,
          label: "acme/api#1",
          repo: "acme/api",
          diagram: view([node("same", { status: "unchanged" }), node("flagged", { status: "unchanged", findings: [{ id: 1, severity: "low", title: "x" }] })]),
        },
        { pr_id: 2, label: "acme/web#2", repo: "acme/web", diagram: view([node("idle", { status: "unchanged" })]) },
      ],
      links: [],
    };
    const flow = joinFlow(quiet, true);
    expect(flow.nodes.filter((n) => n.type === "card").map((n) => n.id)).toEqual(["1:flagged"]);
    expect(flow.hidden).toBe(2);
    const web = flow.nodes.find((n) => n.id === "lane:2");
    expect(web?.data).toMatchObject({ hidden: 1 });
    expect((web?.data as { empty: string | null }).empty).toMatch(/Changed parts only/);
    // A line between PRs keeps both its ends, changed or not.
    expect(joinFlow(DIAGRAM, true).nodes.filter((n) => n.type === "card").map((n) => n.id)).toContain("1:store");
    expect(shownNodes([node("a", { status: "unchanged" })], new Set(["a"]), true)).toHaveLength(1);
  });

  it("knows when there is nothing to draw", () => {
    expect(hasDrawing(null)).toBe(false);
    expect(hasDrawing({ lanes: [{ pr_id: 1, label: "x", repo: "x", diagram: null }], links: [] })).toBe(false);
    expect(hasDrawing(DIAGRAM)).toBe(true);
  });
});
