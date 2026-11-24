import "@xyflow/react/dist/style.css";

import { Background, BackgroundVariant, Controls, ReactFlow, type Node, type NodeProps } from "@xyflow/react";
import { useMemo, useState, type MouseEvent } from "react";

import { anchorLabel, kindLabel } from "../lib/diagram";
import { joinFlow, nodeKey, type LaneData } from "../lib/featureFlow";
import { navigate, useStable } from "../lib/hooks";
import { codeHref, findingHref } from "../lib/workspace";
import type { DiagramNode, FeatureDiagram, FeatureDiagramLink } from "../types";
import { SeverityBadge } from "./Badges";
import { FlowCard, Legend } from "./DiagramTab";

/** A PR's band of the picture: its label, and why it is empty when it is. */
function Lane({ data }: NodeProps<Node<LaneData>>) {
  return (
    <div className="flow-lane">
      <div className="row flow-lane-head">
        <b className="mono small">{data.label}</b>
        {data.hidden > 0 && (
          <span className="xs muted">
            {data.hidden} unchanged part{data.hidden === 1 ? "" : "s"} hidden
          </span>
        )}
      </div>
      {data.empty && <p className="xs muted flow-lane-empty">{data.empty}</p>}
    </div>
  );
}

const NODE_TYPES = { card: FlowCard, lane: Lane };

type Selection = { kind: "node"; key: string } | { kind: "link"; index: number } | null;

function go(href: string) {
  return (e: MouseEvent) => {
    e.preventDefault();
    navigate(href);
  };
}

/** Every PR's diagram as one picture, joined where one PR's code reaches another's. */
export function FeatureDiagramView({ diagram: given }: { diagram: FeatureDiagram }) {
  // The page refetches on any change in the app: lay the picture out again only when it changed.
  const diagram = useStable(given);
  const [changedOnly, setChangedOnly] = useState(true);
  const [selection, setSelection] = useState<Selection>(null);
  const flow = useMemo(() => joinFlow(diagram, changedOnly), [diagram, changedOnly]);
  const nodes = useMemo(
    () => flow.nodes.map((n) => (selection?.kind === "node" && n.id === selection.key ? { ...n, selected: true } : n)),
    [flow, selection],
  );

  const parts = new Map<string, { node: DiagramNode; prId: number; label: string }>();
  for (const lane of diagram.lanes) {
    for (const node of lane.diagram?.nodes ?? []) parts.set(nodeKey(lane.pr_id, node.id), { node, prId: lane.pr_id, label: lane.label });
  }
  const end = (prId: number, nodeId: string): string => {
    const part = parts.get(nodeKey(prId, nodeId));
    return part ? `${part.node.label} (${part.label})` : nodeId;
  };
  const picked = selection?.kind === "node" ? parts.get(selection.key) : undefined;
  const anchor = picked?.node.anchors[0];
  const code =
    picked && anchor ? codeHref(picked.prId, anchor.path, anchor.start_line, picked.node.status === "removed" ? "LEFT" : "RIGHT") : null;
  const pickedLink: FeatureDiagramLink | undefined = selection?.kind === "link" ? diagram.links[selection.index] : undefined;
  const between = diagram.links.filter((l) => !l.finding).length;
  const mismatches = diagram.links.length - between;

  return (
    <div className="stack diagram feature-diagram">
      <div className="row wrap diagram-head">
        <p className="small sub grow">
          Each PR&apos;s diagram in a band of its own.{" "}
          {diagram.links.length === 0
            ? "No connection between the PRs was found."
            : `${String(between)} connection${between === 1 ? "" : "s"} between the PRs${mismatches > 0 ? `, ${String(mismatches)} with a mismatch` : ""}.`}
        </p>
        <label className="check small">
          <input
            type="checkbox"
            checked={changedOnly}
            onChange={(e) => {
              setChangedOnly(e.target.checked);
            }}
          />
          Changed parts only
        </label>
      </div>
      <div className="row wrap">
        <Legend />
        <span className="row wrap xs diagram-legend">
          <span className="row">
            <span className="swatch-line swatch-cross" />
            Between PRs
          </span>
          <span className="row">
            <span className="swatch-line swatch-mismatch" />
            Mismatch
          </span>
        </span>
      </div>
      <div className="two-col">
        <div className="card col-main diagram-canvas feature-diagram-canvas" data-testid="feature-diagram-canvas">
          <ReactFlow
            nodes={nodes}
            edges={flow.edges}
            nodeTypes={NODE_TYPES}
            onNodeClick={(_event, node) => {
              if (node.type === "card") setSelection({ kind: "node", key: node.id });
            }}
            onEdgeClick={(_event, edge) => {
              const index = (edge.data as { link?: number } | undefined)?.link;
              if (index !== undefined) setSelection({ kind: "link", index });
            }}
            onPaneClick={() => {
              setSelection(null);
            }}
            fitView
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
          <section className="card card-pad stack" data-testid="feature-diagram-selected">
            <div className="label">Selected</div>
            {picked && (
              <>
                <div className="stack">
                  <b className="diagram-selected-name">{picked.node.label}</b>
                  <span className="xs muted">
                    <span className="mono">{picked.label}</span> · {kindLabel(picked.node.kind)} · {picked.node.status}
                    {anchorLabel(picked.node) && (
                      <>
                        {" "}
                        · <span className="mono">{anchorLabel(picked.node)}</span>
                      </>
                    )}
                  </span>
                  {picked.node.description && <p className="small sub">{picked.node.description}</p>}
                </div>
                {picked.node.findings.length > 0 && (
                  <ul className="stack">
                    {picked.node.findings.map((f) => (
                      <li key={f.id} className="row small">
                        <SeverityBadge severity={f.severity} />
                        <a href={findingHref(picked.prId, f.id)} onClick={go(findingHref(picked.prId, f.id))}>
                          {f.title}
                        </a>
                      </li>
                    ))}
                  </ul>
                )}
                <div className="row wrap">
                  {code && (
                    <a className="btn btn-sm" href={code} onClick={go(code)}>
                      Open code
                    </a>
                  )}
                  <a
                    className="btn btn-sm btn-quiet"
                    href={`/prs/${String(picked.prId)}?tab=diagram`}
                    onClick={go(`/prs/${String(picked.prId)}?tab=diagram`)}
                  >
                    The PR&apos;s own diagram
                  </a>
                </div>
              </>
            )}
            {pickedLink && (
              <div className="stack small">
                <span>
                  <b>{end(pickedLink.from_pr_id, pickedLink.from_node)}</b> {pickedLink.finding ? "and" : pickedLink.kind}{" "}
                  <b>{end(pickedLink.to_pr_id, pickedLink.to_node)}</b>
                </span>
                {pickedLink.finding ? (
                  <span className="row wrap">
                    <SeverityBadge severity={pickedLink.finding.severity} />
                    <a
                      href={findingHref(pickedLink.from_pr_id, pickedLink.finding.id)}
                      onClick={go(findingHref(pickedLink.from_pr_id, pickedLink.finding.id))}
                    >
                      {pickedLink.finding.title}
                    </a>
                  </span>
                ) : (
                  pickedLink.what && <span className="sub">{pickedLink.what}</span>
                )}
              </div>
            )}
            {!picked && !pickedLink && <p className="small muted">Click a part, or a line between two PRs.</p>}
          </section>
          <details className="card diagram-list">
            <summary className="small">
              <b>Connections as a list</b>
            </summary>
            {diagram.links.length === 0 ? (
              <p className="small muted">None found.</p>
            ) : (
              <ul>
                {diagram.links.map((link, index) => (
                  <li key={index}>
                    {end(link.from_pr_id, link.from_node)} {link.finding ? "mismatches" : link.kind}{" "}
                    {end(link.to_pr_id, link.to_node)}
                    {link.finding ? `: ${link.finding.title}` : link.what ? `: ${link.what}` : ""}
                  </li>
                ))}
              </ul>
            )}
          </details>
        </aside>
      </div>
    </div>
  );
}
