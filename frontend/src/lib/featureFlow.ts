// A feature's diagrams joined into one picture: a lane per PR, stacked top to bottom, each laid
// out left to right as on the PR's own page, with lines between the lanes where a part of one
// PR reaches a part of another. Pure, so the filtering and placement are unit-tested.

import { MarkerType, type Edge, type Node } from "@xyflow/react";

import { layoutDiagram, NODE_HEIGHT, NODE_WIDTH } from "./diagram";
import type { CardData } from "./flow";
import type { DiagramNode, FeatureDiagram, FeatureDiagramLink } from "../types";

export const LANE_HEADER = 44;
export const LANE_GAP = 36;
const LANE_PAD = 16;
const EMPTY_LANE_HEIGHT = 56;
// Wide enough for a band's label and its note on one line, even with one column of parts.
const LANE_MIN_WIDTH = 520;

export interface LaneData extends Record<string, unknown> {
  label: string;
  /** Why the lane has nothing to draw, or null when it has parts. */
  empty: string | null;
  hidden: number;
}

export type FeatureNode = Node<CardData & { prId: number }, "card"> | Node<LaneData, "lane">;

/** A node of a lane, by the PR it belongs to; ids are only unique within one PR. */
export function nodeKey(prId: number, nodeId: string): string {
  return `${String(prId)}:${nodeId}`;
}

/** The parts a lane shows: all of them, or only the changed ones, those with findings and those a line between PRs ends at. */
export function shownNodes(nodes: DiagramNode[], ends: ReadonlySet<string>, changedOnly: boolean): DiagramNode[] {
  if (!changedOnly) return nodes;
  return nodes.filter((n) => n.status !== "unchanged" || n.findings.length > 0 || ends.has(n.id));
}

function linkEnds(links: FeatureDiagramLink[], prId: number): Set<string> {
  const ends = new Set<string>();
  for (const link of links) {
    if (link.from_pr_id === prId) ends.add(link.from_node);
    if (link.to_pr_id === prId) ends.add(link.to_node);
  }
  return ends;
}

function linkLabel(link: FeatureDiagramLink): string {
  if (link.finding) return `mismatch: ${link.finding.title}`;
  return link.what ? `${link.kind}: ${link.what}` : link.kind;
}

export interface JoinedFlow {
  nodes: FeatureNode[];
  edges: Edge[];
  /** Parts left out by "changed only", over all lanes. */
  hidden: number;
}

export function joinFlow(diagram: FeatureDiagram, changedOnly: boolean): JoinedFlow {
  const cards: FeatureNode[] = [];
  const edges: Edge[] = [];
  const shownKeys = new Set<string>();
  let top = 0;
  let width = Math.max(LANE_MIN_WIDTH, NODE_WIDTH + 2 * LANE_PAD);
  let hidden = 0;
  const lanes: { id: string; top: number; height: number; data: LaneData }[] = [];
  for (const lane of diagram.lanes) {
    const all = lane.diagram?.nodes ?? [];
    const shown = shownNodes(all, linkEnds(diagram.links, lane.pr_id), changedOnly);
    hidden += all.length - shown.length;
    const ids = new Set(shown.map((n) => n.id));
    const inside = (lane.diagram?.edges ?? []).filter((e) => ids.has(e.from) && ids.has(e.to));
    const placed = new Map(layoutDiagram(shown, inside).map((p) => [p.id, p]));
    const bottom = Math.max(0, ...[...placed.values()].map((p) => p.y + NODE_HEIGHT));
    const right = Math.max(0, ...[...placed.values()].map((p) => p.x + NODE_WIDTH));
    width = Math.max(width, right + 2 * LANE_PAD);
    const height = shown.length > 0 ? LANE_HEADER + bottom + LANE_PAD : LANE_HEADER + EMPTY_LANE_HEIGHT;
    const empty =
      shown.length > 0
        ? null
        : lane.diagram === null
          ? "No diagram for this PR."
          : "Nothing changed here: turn off “Changed parts only” to see every part.";
    lanes.push({
      id: `lane:${String(lane.pr_id)}`,
      top,
      height,
      data: { label: lane.label, empty, hidden: all.length - shown.length },
    });
    for (const node of shown) {
      const at = placed.get(node.id) ?? { x: 0, y: 0 };
      const key = nodeKey(lane.pr_id, node.id);
      shownKeys.add(key);
      cards.push({
        id: key,
        type: "card",
        position: { x: at.x + LANE_PAD, y: top + LANE_HEADER + at.y },
        data: { node, prId: lane.pr_id },
      });
    }
    inside.forEach((edge, index) => {
      edges.push({
        id: `${String(lane.pr_id)}:${edge.from}-${edge.kind}-${edge.to}-${String(index)}`,
        source: nodeKey(lane.pr_id, edge.from),
        target: nodeKey(lane.pr_id, edge.to),
        label: edge.inferred ? `${edge.kind} (inferred)` : edge.kind,
        className: `flow-edge flow-edge-${edge.status}${edge.inferred ? " flow-inferred" : ""}`,
        ...(edge.inferred ? { style: { strokeDasharray: "6 4" } } : {}),
        markerEnd: { type: MarkerType.ArrowClosed },
      });
    });
    top += height + LANE_GAP;
  }
  // Lanes share one width, so they read as rows of one picture; drawn first, under the parts.
  const nodes: FeatureNode[] = [
    ...lanes.map(
      (lane): FeatureNode => ({
        id: lane.id,
        type: "lane",
        position: { x: 0, y: lane.top },
        data: lane.data,
        style: { width, height: lane.height },
        draggable: false,
        selectable: false,
        zIndex: -1,
      }),
    ),
    ...cards,
  ];
  const order = new Map(diagram.lanes.map((lane, index) => [lane.pr_id, index]));
  diagram.links.forEach((link, index) => {
    // Down to a band below, up to one above: the line never crosses its own band's parts.
    const down = (order.get(link.to_pr_id) ?? 0) > (order.get(link.from_pr_id) ?? 0);
    const source = nodeKey(link.from_pr_id, link.from_node);
    const target = nodeKey(link.to_pr_id, link.to_node);
    if (!shownKeys.has(source) || !shownKeys.has(target)) return;
    edges.push({
      id: `link-${String(index)}`,
      source,
      target,
      sourceHandle: down ? "bottom-out" : "top-out",
      targetHandle: down ? "top-in" : "bottom-in",
      label: linkLabel(link),
      className: link.finding ? "flow-edge flow-edge-mismatch" : "flow-edge flow-edge-cross",
      ...(link.finding ? { style: { strokeDasharray: "4 4" } } : {}),
      animated: !link.finding,
      markerEnd: { type: MarkerType.ArrowClosed },
      data: { link: index },
    });
  });
  return { nodes, edges, hidden };
}

/** Whether there is anything to join: at least one PR with parts to draw. */
export function hasDrawing(diagram: FeatureDiagram | null): diagram is FeatureDiagram {
  return diagram?.lanes.some((lane) => (lane.diagram?.nodes.length ?? 0) > 0) ?? false;
}
