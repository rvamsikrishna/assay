import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { TokenUsage } from "../types";
import { TokenBreakdown } from "./TokenBreakdown";

const SONNET = { model: "claude-sonnet-5-5", input: 150_000, output: 25_000, cache_read: 1_700_000, cache_write: 25_000, total: 1_900_000 };

function usage(overrides: Partial<TokenUsage> = {}): TokenUsage {
  return {
    input: 184_000,
    output: 31_000,
    cache_read: 2_100_000,
    cache_write: 95_000,
    total: 2_410_000,
    by_model: [
      SONNET,
      { model: "claude-opus-5-5", input: 34_000, output: 6000, cache_read: 400_000, cache_write: 70_000, total: 510_000 },
    ],
    ...overrides,
  };
}

describe("TokenBreakdown", () => {
  it("shows the total, then each kind and each model when opened", async () => {
    const user = userEvent.setup();
    render(<TokenBreakdown usage={usage()} />);
    const total = screen.getByText("2.41M tokens");
    expect(total).toHaveAttribute("title", "2,410,000 tokens");
    await user.click(total);
    const panel = within(screen.getByRole("group", { name: "Token breakdown" }));
    const rows: [string, string][] = [
      ["New input", "184k"],
      ["Cache read", "2.1M"],
      ["Cache write", "95k"],
      ["Output", "31k"],
      ["Total", "2.41M"],
      ["claude-sonnet-5-5", "1.9M"],
      ["claude-opus-5-5", "510k"],
    ];
    for (const [label, value] of rows) {
      expect(panel.getByText(label).nextElementSibling).toHaveTextContent(value);
    }
    expect(panel.getByText("87% read from the cache.")).toBeInTheDocument();
  });

  it("leaves out the models with only one, and the cache line with no cache reads", () => {
    const one = usage({ cache_read: 0, total: 310_000, by_model: [SONNET] });
    render(<TokenBreakdown usage={one} />);
    expect(screen.queryByText("claude-sonnet-5-5")).toBeNull();
    expect(screen.queryByText(/read from the cache/)).toBeNull();
  });

  it("shows nothing when no tokens were logged", () => {
    const { container } = render(<TokenBreakdown usage={usage({ input: 0, output: 0, cache_read: 0, cache_write: 0, total: 0, by_model: [] })} />);
    expect(container).toBeEmptyDOMElement();
  });
});
