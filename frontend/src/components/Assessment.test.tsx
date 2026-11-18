import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { makeAgent, makeDetail, makeFinding } from "../test-fixtures";
import { Assessment } from "./Assessment";

describe("Assessment", () => {
  it("lists the checks that ran before the skipped ones, with who chose them and why", () => {
    const detail = makeDetail({
      agents: [
        makeAgent({ slug: "design", name: "Design and architecture", status: "skipped", required: false, selected_by: "triage", selection_reason: "renames only" }),
        makeAgent(),
        makeAgent({ slug: "database", name: "Database and migrations", selection_reason: "the diff adds SQL" }),
      ],
      merge: { same_code: 0, groups: 2, merged: 0, error: "overlapping findings were not compared: timeout" },
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.getByText("Checks: 2 ran, 1 skipped")).toBeInTheDocument();
    expect(screen.getByText("overlapping findings were not compared: timeout")).toBeInTheDocument();
    const rows = screen.getAllByTestId(/^agent-/).map((row) => row.getAttribute("data-testid"));
    expect(rows).toEqual(["agent-security", "agent-database", "agent-design"]);
    const design = within(screen.getByTestId("agent-design"));
    expect(design.getByText("Design and architecture")).toBeInTheDocument();
    expect(design.getByText("Triage:")).toBeInTheDocument();
    expect(design.getByText(/renames only/)).toBeInTheDocument();
    expect(within(screen.getByTestId("agent-database")).getByText("Rule:")).toBeInTheDocument();
  });

  it("keeps findings rejected by verification in their own collapsed list", () => {
    const detail = makeDetail({
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 1, files_examined: [] }],
      findings: [
        makeFinding({ id: 1, title: "Kept" }),
        makeFinding({ id: 2, title: "Refuted", state: "rejected", verification: { status: "refuted", notes: "Guarded." } }),
      ],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(within(screen.getByTestId("heading-security")).queryByText("Refuted")).toBeNull();
    const rejected = screen.getByTestId("rejected-list");
    expect(within(rejected).getByText("Rejected by verification (1)")).toBeInTheDocument();
    expect(within(rejected).getByText("Refuted")).toBeInTheDocument();
  });

  it("marks a finding raised by two different checks as corroborated", () => {
    const detail = makeDetail({
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 2, files_examined: [] }],
      findings: [
        makeFinding({ id: 1, sources: [{ agent: "security" }, { agent: "correctness" }] }),
        makeFinding({ id: 2, title: "Same check twice", sources: [{ agent: "security" }, { agent: "security" }] }),
      ],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(within(screen.getByTestId("finding-1")).getByText("corroborated")).toBeInTheDocument();
    expect(within(screen.getByTestId("finding-2")).queryByText("corroborated")).toBeNull();
  });
});
