import { MarkerType, type Edge, type Node } from "@xyflow/react";

import type { DiagramNode, DiagramView } from "../types";
import { layoutDiagram } from "./diagram";

/** How a node stands in a probe replay: the run is in it now, passed through it, or never reached it. */
export interface NodeReplay {
  state: "now" | "ran" | "idle";
  /** The order it was first reached in (1, 2, ...). */
  order: number | null;
  /** Calls to stubs that stood in for it. */
  stubbed: string[];
}

export type CardData = { node: DiagramNode; replay?: NodeReplay } & Record<string, unknown>;

/** The diagram as React Flow nodes (laid out left to right) and edges (dashed when inferred). */
export function toFlow(diagram: DiagramView): { nodes: Node<CardData>[]; edges: Edge[] } {
  const placed = new Map(layoutDiagram(diagram.nodes, diagram.edges).map((p) => [p.id, p]));
  return {
    nodes: diagram.nodes.map((node) => {
      const at = placed.get(node.id) ?? { x: 0, y: 0 };
      return { id: node.id, type: "card", position: { x: at.x, y: at.y }, data: { node } };
    }),
    edges: diagram.edges.map((edge, index) => ({
      id: `${edge.from}-${edge.kind}-${edge.to}-${index}`,
      source: edge.from,
      target: edge.to,
      label: edge.inferred ? `${edge.kind} (inferred)` : edge.kind,
      className: `flow-edge flow-edge-${edge.status}${edge.inferred ? " flow-inferred" : ""}`,
      ...(edge.inferred ? { style: { strokeDasharray: "6 4" } } : {}),
      markerEnd: { type: MarkerType.ArrowClosed },
    })),
  };
}
