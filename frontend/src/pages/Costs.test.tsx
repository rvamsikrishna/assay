import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { agentsApi } from "../api";
import * as hooks from "../lib/hooks";
import type { CostReport } from "../types";
import { Costs } from "./Costs";

const REPORT: CostReport = {
  totals: { today: 0.25, last_7_days: 1.5, last_30_days: 12.345, all_time: 20 },
  by_pr: [{ pr_id: 3, label: "acme/shop#1", title: "Sortable orders", runs: 2, analyses: 0.5, chat: 0.04, trials: 0.01, total: 0.55, analysis_tokens: 2_410_000 }],
  by_agent: [{ agent: "verifier", runs: 2, reviews: 0.3, trials: 0, average: 0.15, total: 0.3 }],
  by_purpose: [
    { purpose: "Verification", cost: 0.3, calls: 12, tokens: { input: 20_000, output: 4000, cache_read: 160_000, cache_write: 16_000, total: 200_000 } },
    { purpose: "Connection tests", cost: 0, calls: 1, tokens: { input: 0, output: 0, cache_read: 0, cache_write: 0, total: 0 } },
  ],
  by_model: [
    { model: "claude-opus-5-5", cost: 0.3, calls: 12, tokens: { input: 20_000, output: 4000, cache_read: 160_000, cache_write: 16_000, total: 200_000 } },
  ],
  daily: [
    { day: "2026-11-17", cost: 0 },
    { day: "2026-11-18", cost: 0.25 },
  ],
};

describe("Costs", () => {
  it("shows totals and the breakdowns", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "costs").mockResolvedValue(REPORT);
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<Costs version={0} />);
    const totals = await screen.findByTestId("cost-totals");
    expect(totals).toHaveTextContent("Today$0.250");
    expect(totals).toHaveTextContent("Last 30 days$12.35");
    const pr = screen.getByTestId("cost-by-pr");
    expect(pr).toHaveTextContent("acme/shop#1 Sortable orders2$0.5002.41M$0.040$0.010$0.550");
    expect(screen.getByTestId("cost-by-agent")).toHaveTextContent("verifier2$0.150$0.300");
    const purpose = within(screen.getByTestId("cost-by-purpose"));
    const verification = purpose.getByRole("row", { name: /Verification/ });
    expect(verification).toHaveTextContent("Verification12 calls$0.300200k tokens");
    expect(verification).toHaveTextContent("20k new · 160k cache read · 16k cache write · 4k out (80% cached)");
    expect(within(purpose.getByRole("row", { name: /Connection tests/ })).getByText("—")).toBeInTheDocument();
    expect(screen.getByTestId("cost-by-model")).toHaveTextContent("claude-opus-5-5");
    const days = within(screen.getByTestId("cost-by-day")).getAllByRole("row");
    expect(days).toHaveLength(1);
    await user.click(screen.getByRole("link", { name: "acme/shop#1" }));
    expect(go).toHaveBeenCalledWith("/prs/3");
  });

  it("says how much was Claude Code's estimate rather than a bill", async () => {
    vi.spyOn(agentsApi, "costs").mockResolvedValue({
      ...REPORT,
      by_source: { api: { cost: 15, calls: 40 }, claude_code: { cost: 5, calls: 30 } },
    });
    render(<Costs version={0} />);
    expect(await screen.findByTestId("claude-code-share")).toHaveTextContent(
      "$5.000 of the all-time total (30 calls) went through your Claude Code",
    );
  });

  it("says when nothing has been spent", async () => {
    vi.spyOn(agentsApi, "costs").mockResolvedValue({ ...REPORT, by_pr: [] });
    render(<Costs version={0} />);
    expect(await screen.findByText("Nothing spent yet.")).toBeInTheDocument();
  });
});
