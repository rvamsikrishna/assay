import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { rulesApi } from "../api";
import type { DismissalRuleView } from "../types";
import { Rules } from "./Rules";

const RULE: DismissalRuleView = {
  id: 3,
  repo: null,
  repo_id: null,
  category: null,
  path_glob: null,
  pattern: "magic number",
  reason: "Style is enforced by the linter.",
  example_title: "Magic number in retry loop",
  enabled: true,
  hits: 4,
  last_hit_at: "2026-11-19T10:00:00+00:00",
  description: 'findings mentioning "magic number" in every repository',
};

describe("Rules", () => {
  it("lists rules with their hits, and turns one off or deletes it", async () => {
    const user = userEvent.setup();
    vi.spyOn(rulesApi, "list").mockResolvedValue([RULE, { ...RULE, id: 4, enabled: false, hits: 0, last_hit_at: null, reason: "" }]);
    const update = vi.spyOn(rulesApi, "update").mockResolvedValue({ ...RULE, enabled: false });
    const remove = vi.spyOn(rulesApi, "remove").mockResolvedValue({});
    render(<Rules version={0} />);
    const row = within(await screen.findByTestId("rule-3"));
    expect(row.getByText(RULE.description)).toBeInTheDocument();
    expect(row.getByText("Style is enforced by the linter.")).toBeInTheDocument();
    expect(row.getByText("Made from: Magic number in retry loop")).toBeInTheDocument();
    expect(row.getByText("4")).toBeInTheDocument();
    expect(within(screen.getByTestId("rule-4")).getByText("never")).toBeInTheDocument();
    await user.click(row.getByLabelText("Rule 3 on"));
    expect(update).toHaveBeenCalledWith(3, { enabled: false });
    await user.click(row.getByRole("button", { name: "Delete" }));
    expect(remove).toHaveBeenCalledWith(3);
  });

  it("says when there are none, and when an action fails", async () => {
    vi.spyOn(rulesApi, "list").mockResolvedValue([]);
    render(<Rules version={0} />);
    expect(await screen.findByText("No rules yet.")).toBeInTheDocument();
  });

  it("shows a failed change", async () => {
    const user = userEvent.setup();
    vi.spyOn(rulesApi, "list").mockResolvedValue([RULE]);
    vi.spyOn(rulesApi, "remove").mockRejectedValue(new Error("gone"));
    render(<Rules version={0} />);
    await user.click(await screen.findByRole("button", { name: "Delete" }));
    expect(await screen.findByText("gone")).toBeInTheDocument();
  });
});
