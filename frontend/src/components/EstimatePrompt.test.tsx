import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { spendingApi } from "../api";
import type { RunView } from "../types";
import { EstimatePrompt } from "./EstimatePrompt";

const RUN: RunView = {
  id: 9,
  status: "waiting",
  stage: "ingest",
  error: null,
  verdict: null,
  verdict_reason: null,
  summary: null,
  cost_usd: 0,
  created_at: null,
  finished_at: null,
  estimate: { usd: 2.4, pack_tokens: 96_000, agents: 9, verifications: 9 },
  cost_cap: 3,
  cap_reached: false,
};

describe("EstimatePrompt", () => {
  it("says what the review effort adds", () => {
    const estimate = { usd: 2.4, pack_tokens: 96_000, agents: 9, verifications: 9, plan: true, second_rounds: 2 };
    render(<EstimatePrompt prId={4} run={{ ...RUN, estimate }} onDecided={vi.fn()} />);
    expect(screen.getByText(/About 96k tokens/)).toHaveTextContent(
      "Includes a review plan and a second round for 2 agents (review effort). It stops at its cap of $3.00",
    );
  });

  it.each([
    ["Run everything", "all"],
    ["Security and correctness only", "required"],
    ["Skip", "skip"],
  ] as const)("%s", async (button, choice) => {
    const user = userEvent.setup();
    const decide = vi.spyOn(spendingApi, "decide").mockResolvedValue({ status: "queued" });
    const decided = vi.fn();
    render(<EstimatePrompt prId={4} run={RUN} onDecided={decided} />);
    expect(screen.getByText("This analysis may cost about $2.40.")).toBeInTheDocument();
    expect(screen.getByText(/About 96k tokens of context for up to 9 agents/)).toHaveTextContent("cap of $3.00");
    await user.click(screen.getByRole("button", { name: button }));
    expect(decide).toHaveBeenCalledWith(4, 9, choice);
    await vi.waitFor(() => {
      expect(decided).toHaveBeenCalled();
    });
  });

  it("shows a refused decision", async () => {
    const user = userEvent.setup();
    vi.spyOn(spendingApi, "decide").mockRejectedValue(new Error("this analysis is not waiting for a decision"));
    render(<EstimatePrompt prId={4} run={RUN} onDecided={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Skip" }));
    expect(await screen.findByText("this analysis is not waiting for a decision")).toBeInTheDocument();
  });
});
