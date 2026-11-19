import { graphlib, layout } from "@dagrejs/dagre";

import type { DiagramEdge, DiagramNode, Severity } from "../types";

export const NODE_WIDTH = 230;
export const NODE_HEIGHT = 84;

const SEVERITY_RANK: Record<Severity, number> = { critical: 0, high: 1, medium: 2, low: 3, nit: 4 };

export interface Placed {
  id: string;
  x: number;
  y: number;
}

/** Left-to-right layered positions (top-left corners) for the nodes, by dagre. */
export function layoutDiagram(nodes: DiagramNode[], edges: DiagramEdge[]): Placed[] {
  const graph = new graphlib.Graph();
  graph.setGraph({ rankdir: "LR", nodesep: 30, ranksep: 70, marginx: 10, marginy: 10 });
  graph.setDefaultEdgeLabel(() => ({}));
  for (const node of nodes) graph.setNode(node.id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  for (const edge of edges) graph.setEdge(edge.from, edge.to);
  layout(graph);
  return nodes.map((node) => {
    const placed = graph.node(node.id) as { x: number; y: number };
    return { id: node.id, x: placed.x - NODE_WIDTH / 2, y: placed.y - NODE_HEIGHT / 2 };
  });
}

/** The most severe of a node's findings, or null without any. */
export function worstSeverity(node: DiagramNode): Severity | null {
  const sorted = [...node.findings].sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity]);
  return sorted[0]?.severity ?? null;
}

const KIND_LABEL: Record<DiagramNode["kind"], string> = {
  entry_point: "entry point",
  function: "function",
  component: "component",
  data_store: "data store",
  event: "event",
  external_service: "external service",
  config: "config",
};

export function kindLabel(kind: DiagramNode["kind"]): string {
  return KIND_LABEL[kind];
}

/** "app/orders.py:9-14", for the first anchor, or null for a node with none. */
export function anchorLabel(node: DiagramNode): string | null {
  const anchor = node.anchors[0];
  if (!anchor) return null;
  return anchor.start_line === anchor.end_line ? `${anchor.path}:${anchor.start_line}` : `${anchor.path}:${anchor.start_line}-${anchor.end_line}`;
}
