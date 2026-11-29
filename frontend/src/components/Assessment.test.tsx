import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { agentsApi, api } from "../api";
import * as hooks from "../lib/hooks";
import { makeAgent, makeDetail, makeFinding } from "../test-fixtures";
import { Assessment } from "./Assessment";

describe("Assessment", () => {
  it("shows each check's tokens and what the steps outside the checks used", () => {
    const tokens = (input: number, output: number, cache_read: number, cache_write: number) => ({
      input,
      output,
      cache_read,
      cache_write,
      total: input + output + cache_read + cache_write,
    });
    const detail = makeDetail({
      agents: [
        makeAgent({ cost_usd: 0.05, tokens: tokens(4000, 2000, 300_000, 20_000) }),
        makeAgent({ slug: "design", name: "Design", status: "skipped", required: false, cost_usd: 0, tokens: tokens(0, 0, 0, 0) }),
      ],
      token_usage: { ...tokens(10_000, 5000, 400_000, 30_000), by_model: [] },
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.getByText(/326k tokens/)).toBeInTheDocument();
    const security = within(screen.getByTestId("agent-security"));
    expect(security.getByText("324k in · 2k out")).toBeInTheDocument();
    expect(security.getByText("4k new · 300k cache read · 20k cache write · 2k out")).toBeInTheDocument();
    expect(within(screen.getByTestId("agent-design")).getByText("—")).toBeInTheDocument();
    const other = within(screen.getByTestId("agent-other-steps"));
    expect(other.getByText("Other steps")).toBeInTheDocument();
    // The run cost $0.12 less the checks' $0.05, and its tokens less theirs.
    expect(other.getByText("$0.070")).toBeInTheDocument();
    expect(other.getByText("116k in · 3k out")).toBeInTheDocument();
  });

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
    expect(screen.getByTestId("checklists-used")).toHaveTextContent("Checklists used: Python, SQL");
  });

  it("lists the groups a large PR was reviewed in", async () => {
    const user = userEvent.setup();
    const detail = makeDetail();
    const groups = {
      method: "model",
      reason: "grouped by the model",
      groups: [
        { label: "Payments", files: ["pay/a.py", "pay/test_a.py"], part: null },
        { label: "web/", files: ["web/v.ts"], part: null },
      ],
    };
    render(<Assessment detail={{ ...detail, done_run: detail.done_run && { ...detail.done_run, groups } }} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    const list = screen.getByTestId("run-groups");
    expect(list).toHaveTextContent("Reviewed in 2 groups · too large for one review, so grouped by a small model");
    await user.click(screen.getByText("Reviewed in 2 groups"));
    expect(within(list).getByText("pay/a.py, pay/test_a.py")).toBeInTheDocument();
    expect(within(list).getByText("1 file")).toBeInTheDocument();
  });

  it("has no group list for a PR reviewed in one go", () => {
    render(<Assessment detail={makeDetail()} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.queryByTestId("run-groups")).toBeNull();
  });

  it("leaves out the checklists line when none were used", () => {
    const detail = makeDetail();
    render(
      <Assessment
        detail={{ ...detail, context_used: { ...detail.context_used, checklists_used: [] } }}
        onChanged={vi.fn()}
        onShowInDiff={vi.fn()}
      />,
    );
    expect(screen.queryByTestId("checklists-used")).toBeNull();
  });

  it("shows the review plan when the run has one", () => {
    const detail = makeDetail();
    const { rerender } = render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.queryByTestId("review-plan")).toBeNull();
    const plan = {
      written: true,
      level: "high",
      auto: "",
      reason: "review effort is high, which plans every PR",
      summary: "The risk is in the query.",
      risks: [{ path: "api.py", risk: "sort reaches the SQL", severity: "high" as const }],
    };
    rerender(<Assessment detail={{ ...detail, review_plan: plan }} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.getByText("Review plan (1 risk)")).toBeInTheDocument();
  });

  it("lists findings hidden by your rules apart", async () => {
    const user = userEvent.setup();
    const detail = makeDetail({
      findings: [
        makeFinding({ id: 3, title: "Hidden one", state: "suppressed", rule: { id: 1, description: "a rule" } }),
      ],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    const hidden = screen.getByTestId("hidden-list");
    await user.click(within(hidden).getByText("Hidden by your rules (1)"));
    expect(within(hidden).getByText("Hidden one")).toBeInTheDocument();
  });

  it("lists points folded into Test gaps apart, and can show one anyway", async () => {
    const user = userEvent.setup();
    const setState = vi.spyOn(api, "setFindingState").mockResolvedValue({ state: "open" });
    const onChanged = vi.fn();
    const detail = makeDetail({
      findings: [makeFinding({ id: 4, title: "No test for the empty list", state: "folded" })],
    });
    render(<Assessment detail={detail} onChanged={onChanged} onShowInDiff={vi.fn()} />);
    const folded = screen.getByTestId("folded-list");
    await user.click(within(folded).getByText("Listed under Test gaps (1)"));
    await user.click(within(folded).getByRole("button", { name: "No test for the empty list" }));
    await user.click(within(folded).getByRole("button", { name: "Show anyway" }));
    expect(setState).toHaveBeenCalledWith(4, "open");
    expect(onChanged).toHaveBeenCalled();
  });

  it("lists findings fixed since the last analysis apart, and counts the changes", async () => {
    const user = userEvent.setup();
    const base = makeDetail();
    if (base.done_run === null) throw new Error("fixture has no run");
    const detail = makeDetail({
      done_run: { ...base.done_run, tracking: { new: 1, still_open: 2, fixed: 1, rechecked: 3 } },
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 1, files_examined: [] }],
      findings: [
        makeFinding({ id: 1, title: "Still there", change: "still_open" }),
        makeFinding({ id: 2, title: "Gone now", state: "fixed", change: "fixed", change_reason: "removed" }),
      ],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.getByTestId("tracking")).toHaveTextContent("Since the last analysis: 1 new, 2 still open, 1 fixed.");
    const fixed = screen.getByTestId("fixed-list");
    expect(within(fixed).getByText("Fixed since the last analysis (1)")).toBeInTheDocument();
    await user.click(within(fixed).getByText("Fixed since the last analysis (1)"));
    expect(within(fixed).getByText("Gone now")).toBeInTheDocument();
    expect(screen.getAllByText("Gone now")).toHaveLength(1);
    expect(screen.getByText("Still there")).toBeInTheDocument();
  });

  it("says what a re-analysis checked again and what each check kept", () => {
    const base = makeDetail();
    if (base.done_run === null) throw new Error("fixture has no run");
    const detail = makeDetail({
      done_run: { ...base.done_run, incremental: { baseline_run_id: 1, changed: ["api.py"], unchanged_count: 2 } },
      agents: [makeAgent({ files_examined: ["api.py", "config.py"], files_carried: ["config.py"], carried_from_run_id: 1 })],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.getByTestId("incremental")).toHaveTextContent(
      "Re-analysis after new commits: re-checked 1 changed file(s) and kept the results for 2 unchanged file(s).",
    );
    const kept = within(screen.getByTestId("agent-security")).getByText("1 kept from the last analysis");
    expect(kept).toHaveAttribute("title", "config.py");
  });

  it("adds a skipped check to this PR and re-analyses", async () => {
    const user = userEvent.setup();
    const save = vi.spyOn(agentsApi, "setForPr").mockResolvedValue({ add: ["design"], remove: [] });
    const analyse = vi.spyOn(api, "analyse").mockResolvedValue({ run_id: 2 });
    const changed = vi.fn();
    const detail = makeDetail({
      agents: [
        makeAgent(),
        makeAgent({ slug: "design", name: "Design", adjustable: true, status: "skipped", required: false }),
        makeAgent({ slug: "api", name: "API design", adjustable: true }),
      ],
    });
    render(<Assessment detail={detail} onChanged={changed} onShowInDiff={vi.fn()} />);
    expect(within(screen.getByTestId("agent-security")).queryByRole("button")).toBeNull();
    expect(within(screen.getByTestId("agent-api")).getByRole("button", { name: "Remove from this PR" })).toBeInTheDocument();
    expect(screen.queryByTestId("overrides-pending")).toBeNull();

    await user.click(within(screen.getByTestId("agent-design")).getByRole("button", { name: "Add to this PR" }));
    expect(save).toHaveBeenCalledWith(1, { add: ["design"], remove: [] });
    expect(await within(screen.getByTestId("agent-design")).findByRole("button", { name: "Undo add" })).toBeInTheDocument();
    await user.click(within(screen.getByTestId("overrides-pending")).getByRole("button", { name: "Re-analyse now" }));
    expect(analyse).toHaveBeenCalledWith(1);
    expect(changed).toHaveBeenCalled();
  });

  it("shows why a change to the checks was refused", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "setForPr").mockRejectedValue(new Error("Unknown agent: design."));
    const detail = makeDetail({
      pr: { ...makeDetail().pr, agent_overrides: { add: [], remove: ["api"] } },
      agents: [makeAgent({ slug: "api", name: "API design", adjustable: true })],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    // A removal not yet applied: the next analysis will skip it.
    expect(screen.getByTestId("overrides-pending")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Undo remove" }));
    expect(await screen.findByText(/Unknown agent: design\./)).toBeInTheDocument();
  });

  it("hides findings below the repository's strictness until asked", async () => {
    const user = userEvent.setup();
    const detail = makeDetail({
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 2, files_examined: [] }],
      strictness: { ...makeDetail().strictness, name: "relaxed", label: "Relaxed" },
      findings: [makeFinding({ id: 1, title: "Kept" }), makeFinding({ id: 2, title: "Minor", severity: "low", below_strictness: true })],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(screen.queryByText("Minor")).toBeNull();
    await user.click(screen.getByLabelText("Show 1 hidden by this repository's strictness (Relaxed)"));
    expect(screen.getByText("Minor")).toBeInTheDocument();
  });

  it("starts on the first finding of the severity it was opened for", () => {
    const detail = makeDetail({
      headings: [
        { slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 1, files_examined: [] },
        { slug: "tests", label: "Tests", state: "findings", reason: "", finding_count: 2, files_examined: [] },
      ],
      findings: [
        makeFinding({ id: 1, title: "Injection", category: "security" }),
        makeFinding({ id: 2, title: "Untested", category: "tests", severity: "medium" }),
        makeFinding({ id: 3, title: "Also untested", category: "tests", severity: "medium" }),
      ],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} jumpTo="medium" />);
    expect(screen.getByTestId("finding-2")).toHaveClass("is-current");
    expect(screen.getByTestId("finding-1")).not.toHaveClass("is-current");
  });

  it("shows a speculative or below-strictness finding it was opened for", () => {
    const detail = makeDetail({
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 2, files_examined: [] }],
      findings: [
        makeFinding({ id: 1, title: "Guess", severity: "low", confidence: "speculative" }),
        makeFinding({ id: 2, title: "Minor", severity: "nit", below_strictness: true }),
      ],
    });
    const { unmount } = render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} jumpTo="low" />);
    expect(screen.getByTestId("finding-1")).toHaveClass("is-current");
    unmount();
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} jumpTo="nit" />);
    expect(screen.getByTestId("finding-2")).toHaveClass("is-current");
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

  it("lists contract findings raised on linked PRs", async () => {
    const user = userEvent.setup();
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    const detail = makeDetail({
      linked_findings: [
        {
          ...makeFinding({ id: 40, title: "Total renamed on one side only" }),
          from_pr: { id: 3, label: "acme/shop#1", title: "PAY-7 sortable orders" },
        },
      ],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    const section = screen.getByTestId("linked-findings");
    expect(within(section).getByText("From linked PRs (1)")).toBeInTheDocument();
    expect(within(section).getByText("Total renamed on one side only")).toBeInTheDocument();
    await user.click(within(section).getByRole("link", { name: "acme/shop#1" }));
    expect(go).toHaveBeenCalledWith("/prs/3");
  });

  it("says when two different checks raised the same finding", () => {
    const detail = makeDetail({
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 2, files_examined: [] }],
      findings: [
        makeFinding({ id: 1, sources: [{ agent: "security" }, { agent: "correctness" }] }),
        makeFinding({ id: 2, title: "Same check twice", sources: [{ agent: "security" }, { agent: "security" }] }),
      ],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    expect(within(screen.getByTestId("finding-1")).getByText("2 checks agree")).toBeInTheDocument();
    expect(within(screen.getByTestId("finding-2")).queryByText(/checks agree/)).toBeNull();
  });

  it("shortlists the finding under the cursor with i", async () => {
    const user = userEvent.setup();
    const shortlist = vi.spyOn(api, "shortlistFinding").mockResolvedValue({ id: 2, shortlisted: true });
    const changed = vi.fn();
    const detail = makeDetail({
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 1, files_examined: [] }],
      findings: [makeFinding({ id: 2, title: "Injection", category: "security" })],
    });
    render(<Assessment detail={detail} onChanged={changed} onShowInDiff={vi.fn()} />);
    await user.keyboard("i");
    expect(shortlist).not.toHaveBeenCalled();
    await user.keyboard("n");
    await user.keyboard("i");
    expect(shortlist).toHaveBeenCalledWith(2, true);
    expect(changed).toHaveBeenCalled();
    shortlist.mockRejectedValueOnce(new Error("offline"));
    await user.keyboard("i");
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });

  it("asks why after dismissing with d, and after the Dismiss button", async () => {
    const user = userEvent.setup();
    const setState = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    const detail = makeDetail({
      headings: [{ slug: "security", label: "Security risks", state: "findings", reason: "", finding_count: 1, files_examined: [] }],
      findings: [makeFinding({ id: 2, title: "Injection", category: "security" })],
    });
    render(<Assessment detail={detail} onChanged={vi.fn()} onShowInDiff={vi.fn()} />);
    await user.keyboard("n");
    await user.keyboard("d");
    expect(setState).toHaveBeenCalledWith(2, "dismissed");
    expect(await screen.findByTestId("dismissed-notice")).toHaveTextContent("Dismissed Injection. Why?");
    await user.click(screen.getByRole("button", { name: "Duplicate" }));
    expect(setState).toHaveBeenLastCalledWith(2, "dismissed", "duplicate");

    await user.click(screen.getByRole("button", { name: "Close this notice" }));
    expect(screen.queryByTestId("dismissed-notice")).not.toBeInTheDocument();
    await user.click(within(screen.getByTestId("finding-2")).getByRole("button", { name: "Dismiss" }));
    expect(await screen.findByTestId("dismissed-notice")).toHaveTextContent("Dismissed Injection.");
  });
});
