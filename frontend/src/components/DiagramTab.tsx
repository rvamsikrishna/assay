import "@xyflow/react/dist/style.css";

import { Background, Controls, Handle, Position, ReactFlow, type Node, type NodeProps } from "@xyflow/react";
import { useMemo } from "react";

import { anchorLabel, kindLabel, worstSeverity } from "../lib/diagram";
import { toFlow, type CardData } from "../lib/flow";
import type { DiagramLocation, DiagramNode, DiagramView } from "../types";

interface Props {
  diagram: DiagramView | null | undefined;
  /** Opens the diff at a location: a node's anchor. */
  onOpen: (location: DiagramLocation, side: "LEFT" | "RIGHT") => void;
}

function side(node: DiagramNode): "LEFT" | "RIGHT" {
  return node.status === "removed" ? "LEFT" : "RIGHT";
}

/** One node: a status strip, its kind and name, where it is, and its findings. */
function Card({ data }: NodeProps<Node<CardData>>) {
  const { node } = data;
  const worst = worstSeverity(node);
  const where = anchorLabel(node);
  return (
    <div
      className={`flow-card flow-${node.status}${node.anchors.length > 0 ? " flow-clickable" : ""}`}
      title={node.description}
      data-testid={`flow-node-${node.id}`}
    >
      <Handle type="target" position={Position.Left} />
      <div className="flow-card-head">
        <span className="flow-kind">{kindLabel(node.kind)}</span>
        {node.status !== "unchanged" && <span className="flow-status">{node.status}</span>}
        {worst && (
          <span className={`badge sev-${worst}`} title={node.findings.map((f) => f.title).join("\n")}>
            {node.findings.length} {worst}
          </span>
        )}
      </div>
      <div className="flow-label">{node.label}</div>
      {where && <div className="mono small muted flow-where">{where}</div>}
      {node.claimed_status && (
        <div className="small warn" title="The code at its lines did not change">
          said {node.claimed_status}, not shown in the diff
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const NODE_TYPES = { card: Card };

/** The flow the PR changes: a left-to-right graph (click a part to open its code), and a list. */
export function DiagramTab({ diagram, onOpen }: Props) {
  const flow = useMemo(() => (diagram?.applicable && diagram.nodes.length > 0 ? toFlow(diagram) : null), [diagram]);
  if (!diagram) return <p className="muted">No diagram for this analysis. Re-analyse to draw one.</p>;
  if (diagram.error) return <p className="muted">No diagram: {diagram.error}</p>;
  if (!diagram.applicable || !flow) return <p className="muted">No flow to draw: {diagram.reason || "nothing to show"}.</p>;
  const corrected = diagram.dropped.statuses ?? 0;
  const labels = new Map(diagram.nodes.map((n) => [n.id, n.label]));
  const open = (node: DiagramNode): void => {
    const anchor = node.anchors[0];
    if (anchor) onOpen(anchor, side(node));
  };

  return (
    <div className="diagram">
      <p className="muted small">
        Drawn by the model from the diff and checked against it. Dashed lines are connections the code does not show.
        Click a part to open its code.
        {corrected > 0 && ` ${corrected} part(s) said to change are shown as unchanged: their lines did not change.`}
      </p>
      <div className="diagram-canvas" data-testid="diagram-canvas">
        <ReactFlow
          nodes={flow.nodes}
          edges={flow.edges}
          nodeTypes={NODE_TYPES}
          onNodeClick={(_event, node) => {
            open(node.data.node);
          }}
          fitView
          // Small graphs fit without being blown up past their natural size.
          fitViewOptions={{ maxZoom: 1 }}
          nodesConnectable={false}
          nodesDraggable={false}
          proOptions={{ hideAttribution: true }}
        >
          <Background />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <details className="diagram-list">
        <summary>The same as a list</summary>
        <ul>
          {diagram.nodes.map((node) => (
            <li key={node.id}>
              {kindLabel(node.kind)}{" "}
              {node.anchors.length > 0 ? (
                <button
                  type="button"
                  className="link-button"
                  onClick={() => {
                    open(node);
                  }}
                >
                  {node.label}
                </button>
              ) : (
                <strong>{node.label}</strong>
              )}{" "}
              ({node.status}){anchorLabel(node) && ` at ${anchorLabel(node) ?? ""}`}
              {node.findings.length > 0 && ` — ${node.findings.length} finding(s)`}
            </li>
          ))}
        </ul>
        <ul>
          {diagram.edges.map((edge, index) => (
            <li key={index}>
              {labels.get(edge.from)} {edge.kind} {labels.get(edge.to)}
              {edge.inferred ? " (inferred)" : ""}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}
