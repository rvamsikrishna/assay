import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";

import type { DiagramNode, DiagramView, FeatureDiagram } from "../types";
import { FeatureDiagramView } from "./FeatureDiagram";

function node(id: string, overrides: Partial<DiagramNode> = {}): DiagramNode {
  return {
    id,
    kind: "function",
    label: id,
    status: "modified",
    description: `${id} does things`,
    anchors: [{ path: "api.py", start_line: 4, end_line: 7 }],
    findings: [],
    ...overrides,
  };
}

function view(nodes: DiagramNode[]): DiagramView {
  return { applicable: true, reason: "", error: null, nodes, edges: [], dropped: {} };
}

const DIAGRAM: FeatureDiagram = {
  lanes: [
    {
      pr_id: 1,
      label: "acme/api#1",
      repo: "acme/api",
      diagram: view([
        node("refund", { label: "create_refund", findings: [{ id: 5, severity: "high", title: "Not idempotent" }] }),
        node("ledger", { label: "ledger table", status: "unchanged", kind: "data_store" }),
      ]),
    },
    { pr_id: 2, label: "acme/web#2", repo: "acme/web", diagram: view([node("button", { label: "RefundButton", status: "removed" })]) },
  ],
  links: [
    { from_pr_id: 2, from_node: "button", to_pr_id: 1, to_node: "refund", kind: "calls", what: "POST /refunds", finding: null },
  ],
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

describe("FeatureDiagramView", () => {
  it("draws each PR in a band and lists the connections", async () => {
    const user = userEvent.setup();
    render(<FeatureDiagramView diagram={DIAGRAM} />);
    expect(screen.getByText(/1 connection between the PRs\./)).toBeInTheDocument();
    expect(await screen.findByTestId("flow-node-refund")).toHaveTextContent("1 high");
    expect(screen.getByText("acme/web#2")).toBeInTheDocument();
    // The unchanged table is left out until you ask for every part.
    expect(screen.queryByTestId("flow-node-ledger")).toBeNull();
    expect(screen.getByText("1 unchanged part hidden")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Changed parts only" }));
    expect(await screen.findByTestId("flow-node-ledger")).toBeInTheDocument();
    await user.click(screen.getByText("Connections as a list"));
    expect(screen.getByText("RefundButton (acme/web#2) calls create_refund (acme/api#1): POST /refunds")).toBeInTheDocument();
  });

  it("shows a part's PR, findings and code links", async () => {
    render(<FeatureDiagramView diagram={DIAGRAM} />);
    const panel = screen.getByTestId("feature-diagram-selected");
    expect(panel).toHaveTextContent("Click a part, or a line between two PRs.");
    fireEvent.click(await screen.findByTestId("flow-node-refund"));
    expect(panel).toHaveTextContent("acme/api#1");
    expect(within(panel).getByRole("link", { name: "Not idempotent" })).toHaveAttribute("href", "/prs/1?finding=5");
    expect(within(panel).getByRole("link", { name: "Open code" })).toHaveAttribute("href", "/prs/1?path=api.py&line=4&side=RIGHT");
    expect(within(panel).getByRole("link", { name: "The PR's own diagram" })).toHaveAttribute("href", "/prs/1?tab=diagram");
    // A removed part opens the old side of the diff.
    fireEvent.click(screen.getByTestId("flow-node-button"));
    expect(within(panel).getByRole("link", { name: "Open code" })).toHaveAttribute("href", "/prs/2?path=api.py&line=4&side=LEFT");
  });

  it("says when the PRs do not connect, and names a mismatch", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<FeatureDiagramView diagram={{ ...DIAGRAM, links: [] }} />);
    expect(screen.getByText(/No connection between the PRs was found\./)).toBeInTheDocument();
    await user.click(screen.getByText("Connections as a list"));
    expect(screen.getByText("None found.")).toBeInTheDocument();
    rerender(
      <FeatureDiagramView
        diagram={{
          ...DIAGRAM,
          links: [
            ...DIAGRAM.links,
            {
              from_pr_id: 2,
              from_node: "button",
              to_pr_id: 1,
              to_node: "refund",
              kind: "mismatch",
              what: "Amount in pounds",
              finding: { id: 8, severity: "medium", title: "Amount in pounds" },
            },
          ],
        }}
      />,
    );
    expect(screen.getByText(/1 connection between the PRs, 1 with a mismatch\./)).toBeInTheDocument();
    expect(screen.getByText("RefundButton (acme/web#2) mismatches create_refund (acme/api#1): Amount in pounds")).toBeInTheDocument();
  });
});
