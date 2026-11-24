import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as hooks from "../lib/hooks";
import { rememberTab } from "../lib/workspace";
import type { FeatureTab } from "../types";
import { FeatureSwitcher, SwitcherWhileLoading } from "./FeatureSwitcher";

function tab(id: number, repo: string, overrides: Partial<FeatureTab> = {}): FeatureTab {
  return { id, repo, number: id, title: `PR ${String(id)}`, risk_score: 40, verdict: "safe", status: "done", ...overrides };
}

const FEATURE = {
  id: 4,
  label: "Refunds",
  kind: "feature" as const,
  members: [tab(1, "acme/api"), tab(2, "acme/web", { verdict: "needs_changes", status: "running" })],
};

describe("FeatureSwitcher", () => {
  afterEach(() => {
    sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it("lists the feature and its PRs, marking the page you are on", () => {
    rememberTab(2, "changes");
    render(<FeatureSwitcher feature={FEATURE} current={1} />);
    const nav = screen.getByRole("navigation", { name: "Pull requests in this feature" });
    expect(nav).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Refunds/ })).toHaveAttribute("href", "/features/4");
    const api = screen.getByRole("link", { name: /api#1/ });
    expect(api).toHaveAttribute("aria-current", "page");
    expect(api).toHaveTextContent("Safe to approve");
    // The web PR opens on the tab you left it on, and says it is being analysed.
    const web = screen.getByRole("link", { name: /web#2/ });
    expect(web).toHaveAttribute("href", "/prs/2?tab=changes");
    expect(web).toHaveTextContent("Analysing…");
  });

  it("moves along with [ and ], and with a click", async () => {
    const user = userEvent.setup();
    const navigate = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<FeatureSwitcher feature={{ ...FEATURE, kind: "batch" }} current={1} />);
    expect(screen.getByRole("navigation", { name: "Pull requests in this batch" })).toBeInTheDocument();
    await user.keyboard("]");
    expect(navigate).toHaveBeenLastCalledWith("/prs/2");
    // "[[" types one "[": a single one starts a key name.
    await user.keyboard("[[");
    expect(navigate).toHaveBeenLastCalledWith("/features/4");
    await user.click(screen.getByRole("link", { name: /web#2/ }));
    expect(navigate).toHaveBeenLastCalledWith("/prs/2");
  });

  it("stays put at either end", async () => {
    const user = userEvent.setup();
    const navigate = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<FeatureSwitcher feature={FEATURE} current="feature" />);
    await user.keyboard("[[");
    expect(navigate).not.toHaveBeenCalled();
  });

  it("is shown again while the next page of the feature loads", () => {
    const { unmount } = render(<FeatureSwitcher feature={FEATURE} current="feature" />);
    unmount();
    const { container, rerender } = render(<SwitcherWhileLoading prId={2} />);
    expect(screen.getByRole("link", { name: /web#2/ })).toHaveAttribute("aria-current", "page");
    rerender(<SwitcherWhileLoading featureId={4} />);
    expect(screen.getByRole("link", { name: /Refunds/ })).toHaveAttribute("aria-current", "page");
    rerender(<SwitcherWhileLoading prId={99} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<SwitcherWhileLoading featureId={5} />);
    expect(container).toBeEmptyDOMElement();
  });
});
