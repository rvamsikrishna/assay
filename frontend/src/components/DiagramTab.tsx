import "@xyflow/react/dist/style.css";

import { Background, BackgroundVariant, Controls, Handle, Position, ReactFlow, type Node, type NodeProps } from "@xyflow/react";
import { useMemo, useState } from "react";

import { anchorLabel, kindLabel, worstSeverity } from "../lib/diagram";
import { toFlow, type CardData } from "../lib/flow";
import type { DiagramLocation, DiagramNode, DiagramView } from "../types";
import { SeverityBadge } from "./Badges";

interface Props {
  diagram: DiagramView | null | undefined;
  /** Opens the diff at a location: a node's anchor. */
  onOpen: (location: DiagramLocation, side: "LEFT" | "RIGHT") => void;
  /** Starts a chat question about a node's lines. */
  onAsk?: (location: DiagramLocation) => void;
}

function side(node: DiagramNode): "LEFT" | "RIGHT" {
  return node.status === "removed" ? "LEFT" : "RIGHT";
}

/** One node: its kind and status, name, where it is, and its findings. */
function Card({ data, selected }: NodeProps<Node<CardData>>) {
  const { node } = data;
  const worst = worstSeverity(node);
  const where = anchorLabel(node);
  const classes = ["flow-card", `flow-${node.status}`];
  if (node.anchors.length > 0) classes.push("flow-clickable");
  if (node.claimed_status) classes.push("flow-unproven");
  if (selected) classes.push("is-selected");
  return (
    <div className={classes.join(" ")} title={node.description} data-testid={`flow-node-${node.id}`}>
      <Handle type="target" position={Position.Left} />
      <div className="flow-card-head">
        <span className="flow-kind">{kindLabel(node.kind)}</span>
        {node.status !== "unchanged" && <span className="flow-status">· {node.status}</span>}
      </div>
      <div className="row flow-label">
        <b>{node.label}</b>
        {worst && (
          <span className={`badge sev-${worst}`} title={node.findings.map((f) => f.title).join("\n")}>
            {node.findings.length} {worst}
          </span>
        )}
      </div>
      {where && <div className="mono xs muted flow-where">{where}</div>}
      {node.claimed_status && (
        <div className="xs state-warn" title="The code at its lines did not change">
          said {node.claimed_status}, not shown in the diff
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const NODE_TYPES = { card: Card };

function Legend() {
  return (
    <div className="row wrap xs diagram-legend" aria-label="Legend">
      <span className="row">
        <span className="swatch swatch-added" />
        Added
      </span>
      <span className="row">
        <span className="swatch swatch-modified" />
        Modified
      </span>
      <span className="row">
        <span className="swatch" />
        Unchanged
      </span>
      <span className="row">
        <span className="swatch-line" />
        Not shown by the code
      </span>
    </div>
  );
}

/** The flow the PR changes: a left-to-right graph, the part you picked, and the same as a list. */
export function DiagramTab({ diagram, onOpen, onAsk }: Props) {
  const flow = useMemo(() => (diagram?.applicable && diagram.nodes.length > 0 ? toFlow(diagram) : null), [diagram]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  if (!diagram) return <p className="muted">No diagram for this analysis. Re-analyse to draw one.</p>;
  if (diagram.error) return <p className="muted">No diagram: {diagram.error}</p>;
  if (!diagram.applicable || !flow) return <p className="muted">No flow to draw: {diagram.reason || "nothing to show"}.</p>;
  const corrected = diagram.dropped.statuses ?? 0;
  const labels = new Map(diagram.nodes.map((n) => [n.id, n.label]));
  const selected = diagram.nodes.find((n) => n.id === selectedId) ?? null;
  const open = (node: DiagramNode): void => {
    const anchor = node.anchors[0];
    if (anchor) onOpen(anchor, side(node));
  };

  return (
    <div className="stack diagram">
      <div className="row wrap diagram-head">
        <p className="small sub grow">
          Drawn by the model from the diff and checked against it. Click a part to see its findings and open its code.
        </p>
        <Legend />
      </div>
      <div className="two-col">
        <div className="card col-main diagram-canvas" data-testid="diagram-canvas">
          <ReactFlow
            nodes={flow.nodes.map((n) => ({ ...n, selected: n.id === selectedId }))}
            edges={flow.edges}
            nodeTypes={NODE_TYPES}
            onNodeClick={(_event, node) => {
              setSelectedId(node.id);
            }}
            onPaneClick={() => {
              setSelectedId(null);
            }}
            fitView
            // Small graphs fit without being blown up past their natural size.
            fitViewOptions={{ maxZoom: 1 }}
            nodesConnectable={false}
            nodesDraggable={false}
            proOptions={{ hideAttribution: true }}
          >
            <Background variant={BackgroundVariant.Dots} gap={16} size={1} />
            <Controls showInteractive={false} position="bottom-left" />
          </ReactFlow>
        </div>
        <aside className="stack col-side diagram-side" aria-label="Selected part">
          <section className="card card-pad stack" data-testid="diagram-selected">
            <div className="label">Selected</div>
            {selected ? (
              <>
                <div className="stack">
                  <b className="diagram-selected-name">{selected.label}</b>
                  <span className="xs muted">
                    {kindLabel(selected.kind)} · {selected.status}
                    {anchorLabel(selected) && (
                      <>
                        {" "}
                        · <span className="mono">{anchorLabel(selected)}</span>
                      </>
                    )}
                  </span>
                  {selected.description && <p className="small sub">{selected.description}</p>}
                </div>
                {selected.findings.length > 0 && (
                  <ul className="stack">
                    {selected.findings.map((f) => (
                      <li key={f.id} className="row small">
                        <SeverityBadge severity={f.severity} />
                        {f.title}
                      </li>
                    ))}
                  </ul>
                )}
                {selected.anchors.length > 0 && (
                  <div className="row">
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        open(selected);
                      }}
                    >
                      Open code
                    </button>
                    {onAsk && selected.anchors[0] && (
                      <button
                        type="button"
                        className="btn btn-sm btn-quiet"
                        onClick={() => {
                          if (selected.anchors[0]) onAsk(selected.anchors[0]);
                        }}
                      >
                        Ask about it
                      </button>
                    )}
                  </div>
                )}
              </>
            ) : (
              <p className="small muted">Click a part of the diagram.</p>
            )}
          </section>
          {corrected > 0 && (
            <p className="notice notice-warn">
              {corrected} part(s) said to change are shown as unchanged: their lines did not change. Dashed parts are not
              in the diff at all.
            </p>
          )}
          <details className="card diagram-list">
            <summary className="small">
              <b>The same as a list</b>
            </summary>
            <ul>
              {diagram.nodes.map((node) => (
                <li key={node.id}>
                  {kindLabel(node.kind)}{" "}
                  {node.anchors.length > 0 ? (
                    <button
                      type="button"
                      className="linkbtn"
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
        </aside>
      </div>
    </div>
  );
}
