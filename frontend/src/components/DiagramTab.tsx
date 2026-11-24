import "@xyflow/react/dist/style.css";

import { Background, BackgroundVariant, Controls, Handle, Position, ReactFlow, type Node, type NodeProps } from "@xyflow/react";
import { useMemo, useState } from "react";

import { anchorLabel, kindLabel, worstSeverity } from "../lib/diagram";
import { useStable } from "../lib/hooks";
import { toFlow, type CardData } from "../lib/flow";
import { diagramReplay, edgeKey, nextCall, stepText, stubbedNodes, type StackEntry } from "../lib/replay";
import type { DiagramLocation, DiagramNode, DiagramView, ProbeRunView, TraceStep } from "../types";
import { SeverityBadge } from "./Badges";

interface Props {
  diagram: DiagramView | null | undefined;
  /** Opens the diff at a location: a node's anchor. */
  onOpen: (location: DiagramLocation, side: "LEFT" | "RIGHT") => void;
  /** Starts a chat question about a node's lines. */
  onAsk?: (location: DiagramLocation) => void;
  /** A recorded probe run to follow over the diagram, at a step. */
  replay?: {
    run: ProbeRunView;
    step: number;
    onStep: (step: number) => void;
    /** Back to the replay in the code, at the same step. */
    onBack: () => void;
    onClose: () => void;
  };
}

function side(node: DiagramNode): "LEFT" | "RIGHT" {
  return node.status === "removed" ? "LEFT" : "RIGHT";
}

/** One node: its kind and status, name, where it is, and its findings. Also drawn in a feature's joined diagram. */
export function FlowCard({ data, selected }: NodeProps<Node<CardData>>) {
  const { node, replay } = data;
  const worst = worstSeverity(node);
  const where = anchorLabel(node);
  const classes = ["flow-card", `flow-${node.status}`];
  if (node.anchors.length > 0) classes.push("flow-clickable");
  if (node.claimed_status) classes.push("flow-unproven");
  if (selected) classes.push("is-selected");
  if (replay) classes.push(`flow-replay-${replay.state}`);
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
      {replay?.order && (
        <span className="flow-order" title={replay.state === "now" ? "The run is here" : "Reached in this order"}>
          {replay.order}
        </span>
      )}
      {replay && replay.stubbed.length > 0 && (
        <div className="xs flow-stubbed" title={replay.stubbed.join(", ")}>
          stubbed: {replay.stubbed[0]}
          {replay.stubbed.length > 1 ? ` (+${String(replay.stubbed.length - 1)})` : ""}
        </div>
      )}
      {node.claimed_status && (
        <div className="xs state-warn" title="The code at its lines did not change">
          said {node.claimed_status}, not shown in the diff
        </div>
      )}
      <Handle type="source" position={Position.Right} />
      {/* Lines between the bands of a feature's joined diagram leave and arrive top and bottom. */}
      <Handle type="target" position={Position.Top} id="top-in" />
      <Handle type="source" position={Position.Top} id="top-out" />
      <Handle type="target" position={Position.Bottom} id="bottom-in" />
      <Handle type="source" position={Position.Bottom} id="bottom-out" />
    </div>
  );
}

const NODE_TYPES = { card: FlowCard };

export function Legend() {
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

interface ReplayBarProps {
  steps: TraceStep[];
  step: number;
  others: StackEntry[];
  /** The run is in code no part of the diagram covers. */
  outside: boolean;
  onStep: (step: number) => void;
  onBack: () => void;
  onClose: () => void;
}

/** Controls for following a probe run over the diagram, and the code it reached outside it. */
function ReplayBar({ steps, step, others, outside, onStep, onBack, onClose }: ReplayBarProps) {
  const last = Math.max(0, steps.length - 1);
  const at = Math.min(step, last);
  const current = steps[at];
  const go = (to: number): void => {
    onStep(Math.max(0, Math.min(last, to)));
  };
  return (
    <section className="card card-pad stack diagram-replay" aria-label="Probe replay">
      <div className="row wrap">
        <b>Following a probe run</b>
        <span className="small">
          Step {at + 1} of {steps.length}
          {current ? `: ${stepText(current)}` : ""}
        </span>
        {outside && <span className="tag tag-warn">In code outside the diagram</span>}
        <span className="push-end row">
          <button type="button" className="btn btn-sm" onClick={onBack}>
            Back to the code
          </button>
          <button type="button" className="btn btn-sm btn-quiet" onClick={onClose}>
            Stop following
          </button>
        </span>
      </div>
      <div className="row wrap">
        <button
          type="button"
          className="btn btn-sm"
          disabled={at === 0}
          onClick={() => {
            go(nextCall(steps, at, -1));
          }}
        >
          Previous call
        </button>
        <button
          type="button"
          className="btn btn-sm"
          disabled={at === 0}
          onClick={() => {
            go(at - 1);
          }}
        >
          Back
        </button>
        <button
          type="button"
          className="btn btn-sm btn-primary"
          disabled={at === last}
          onClick={() => {
            go(at + 1);
          }}
        >
          Next
        </button>
        <button
          type="button"
          className="btn btn-sm"
          disabled={at === last}
          onClick={() => {
            go(nextCall(steps, at, 1));
          }}
        >
          Next call
        </button>
        <input
          className="grow"
          type="range"
          min={0}
          max={last}
          value={at}
          aria-label="Replay step"
          onChange={(e) => {
            go(Number(e.target.value));
          }}
        />
      </div>
      {others.length > 0 && (
        <p className="xs muted">
          Also reached, outside the diagram: {others.map((o) => `${o.function} (${o.path}:${String(o.line)})`).join(", ")}
        </p>
      )}
    </section>
  );
}

/** The flow the PR changes: a left-to-right graph, the part you picked, and the same as a list. */
export function DiagramTab({ diagram: given, onOpen, onAsk, replay }: Props) {
  // Refetched on every change in the app: lay the graph out again only when it changed.
  const diagram = useStable(given);
  const flow = useMemo(() => (diagram?.applicable && diagram.nodes.length > 0 ? toFlow(diagram) : null), [diagram]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const run = replay?.run;
  const step = replay?.step ?? 0;
  const steps = useMemo(() => run?.result?.trace?.steps ?? [], [run]);
  const followed = useMemo(() => (run && diagram ? diagramReplay(steps, diagram.nodes, step) : null), [run, diagram, steps, step]);
  const stubbed = useMemo(
    () => (run && diagram ? stubbedNodes(diagram.nodes, run.result?.calls ?? []) : new Map<string, string[]>()),
    [run, diagram],
  );
  // New node objects make React Flow measure the nodes again before it draws edges, so they
  // are built only when what they show changes.
  const nodes = useMemo(
    () =>
      (flow?.nodes ?? []).map((n) => {
        const shown = { ...n, selected: n.id === selectedId };
        if (!followed) return shown;
        const state = followed.current === n.id ? "now" : followed.reached.has(n.id) ? "ran" : "idle";
        return {
          ...shown,
          data: {
            ...n.data,
            replay: {
              state,
              order: followed.reached.get(n.id) ?? null,
              stubbed: stubbed.get(n.id) ?? [],
            },
          },
        };
      }),
    [flow, selectedId, followed, stubbed],
  );
  const edges = useMemo(
    () =>
      followed
        ? (flow?.edges ?? []).map((edge) => {
            const passed = followed.edges.get(edgeKey(edge.source, edge.target));
            return passed === undefined
              ? {
                  ...edge,
                  className: `${edge.className ?? ""} flow-replay-idle`,
                }
              : {
                  ...edge,
                  label: passed,
                  className: `${edge.className ?? ""} flow-replay-ran`,
                  animated: true,
                };
          })
        : (flow?.edges ?? []),
    [flow, followed],
  );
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
      {replay && followed && (
        <ReplayBar
          steps={steps}
          step={step}
          others={followed.others}
          outside={followed.outside}
          onStep={replay.onStep}
          onBack={replay.onBack}
          onClose={replay.onClose}
        />
      )}
      <div className="two-col">
        <div className="card col-main diagram-canvas" data-testid="diagram-canvas">
          <ReactFlow
            nodes={nodes}
            edges={edges}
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
