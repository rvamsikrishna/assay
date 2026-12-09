import { graphlib, layout } from "@dagrejs/dagre";

import type { DiagramEdge, DiagramNode, Severity } from "../types";

export const NODE_WIDTH = 230;
export const NODE_HEIGHT = 84;

const SEVERITY_RANK: Record<Severity, number> = { critical: 0, high: 1, medium: 2, low: 3, nit: 4 };

export interface Placed {
  id: string;
  x: number;
  y: number;
  /** The height the card was given room for (nodeHeight). */
  height: number;
}

// Sizes from .flow-card in styles.css: the text column inside the padding and border, and
// rough widths of a character in the label (15px, bold) and in the location line (mono, 12px).
const TEXT_WIDTH = NODE_WIDTH - 2 * 16 - 4;
const LABEL_CHAR = 8.6;
const LABEL_LINE = 22;
const SMALL_CHAR = 7.3;
const SMALL_LINE = 17;
// The padding, the border and the kind line above the label.
const CARD_CHROME = 2 * 12 + 4 + SMALL_LINE + 2;

function lines(width: number): number {
  return Math.max(1, Math.ceil(width / TEXT_WIDTH));
}

/**
 * How tall a node's card will draw, estimated from what it shows, so the layout leaves room
 * for a long label that wraps; at least NODE_HEIGHT. A guess on the large side only adds space.
 */
export function nodeHeight(node: DiagramNode): number {
  const worst = worstSeverity(node);
  const label = node.label.length * LABEL_CHAR;
  const badge = worst ? 6 + 12 + `${String(node.findings.length)} ${worst}`.length * 7.5 : 0;
  // The label and badge share a wrapping row: a label that wraps fills it, so the badge then
  // takes a line of its own.
  const labelLines = label + badge <= TEXT_WIDTH ? 1 : lines(label) + (worst ? 1 : 0);
  let height = CARD_CHROME + labelLines * LABEL_LINE;
  const where = anchorLabel(node);
  if (where) height += lines(where.length * SMALL_CHAR) * SMALL_LINE;
  if (node.claimed_status) height += lines(40 * SMALL_CHAR) * SMALL_LINE;
  return Math.max(NODE_HEIGHT, Math.ceil(height));
}

/** Left-to-right layered positions (top-left corners) for the nodes, by dagre. */
export function layoutDiagram(nodes: DiagramNode[], edges: DiagramEdge[]): Placed[] {
  const graph = new graphlib.Graph();
  graph.setGraph({ rankdir: "LR", nodesep: 30, ranksep: 70, marginx: 10, marginy: 10 });
  graph.setDefaultEdgeLabel(() => ({}));
  const heights = new Map(nodes.map((node) => [node.id, nodeHeight(node)]));
  for (const node of nodes) graph.setNode(node.id, { width: NODE_WIDTH, height: heights.get(node.id) ?? NODE_HEIGHT });
  for (const edge of edges) graph.setEdge(edge.from, edge.to);
  layout(graph);
  return nodes.map((node) => {
    const placed = graph.node(node.id) as { x: number; y: number };
    const height = heights.get(node.id) ?? NODE_HEIGHT;
    return { id: node.id, x: placed.x - NODE_WIDTH / 2, y: placed.y - height / 2, height };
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
