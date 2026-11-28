import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ReviewPlan } from "./ReviewPlan";

describe("ReviewPlan", () => {
  it("shows the summary and the risks per file, collapsed until opened", async () => {
    const user = userEvent.setup();
    render(
      <ReviewPlan
        plan={{
          written: true,
          level: "high",
          auto: "",
          reason: "review effort is high, which plans every PR",
          summary: "The risk is in the <b>query</b>.",
          risks: [
            { path: "api.py", risk: "sort reaches the SQL", severity: "high" },
            { path: "config.py", risk: "a token is committed", severity: "medium" },
          ],
        }}
      />,
    );
    const summary = screen.getByText("Review plan (2 risks)");
    expect(screen.getByText("The risk is in the <b>query</b>.")).not.toBeVisible();
    await user.click(summary);
    // Model text stays plain text: the markup is shown, not rendered.
    expect(screen.getByText("The risk is in the <b>query</b>.")).toBeVisible();
    const items = within(screen.getByRole("list", { name: "Risks by file" })).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "High api.py: sort reaches the SQL",
      "Medium config.py: a token is committed",
    ]);
  });

  it("says why there is no plan", async () => {
    const user = userEvent.setup();
    render(
      <ReviewPlan
        plan={{
          written: false,
          level: "medium",
          auto: "",
          reason: "the change is below the size threshold for a plan",
          summary: "",
          risks: [],
        }}
      />,
    );
    await user.click(screen.getByText("Review plan: none"));
    expect(screen.queryByText(/chosen by Auto/)).toBeNull();
    expect(screen.getByText("No plan was written: the change is below the size threshold for a plan.")).toBeVisible();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("says which effort Auto chose and why", async () => {
    const user = userEvent.setup();
    render(
      <ReviewPlan
        plan={{
          written: false,
          level: "low",
          auto: "a small change (12 lines) to no sensitive area",
          reason: "review effort is low, which writes no plan",
          summary: "",
          risks: [],
        }}
      />,
    );
    await user.click(screen.getByText("Review plan: none"));
    expect(
      screen.getByText("Review effort low, chosen by Auto: a small change (12 lines) to no sensitive area."),
    ).toBeVisible();
    expect(screen.queryByText(/reviewed on/)).toBeNull();
  });

  it("says when Auto put reviewers on a stronger model, and why", async () => {
    const user = userEvent.setup();
    render(
      <ReviewPlan
        plan={{
          written: false,
          level: "medium",
          auto: "it changes 2281 lines and touches no sensitive area",
          deep: {
            model: "claude-opus-5-5",
            agents: ["security", "correctness"],
            reason: "its changes involve transactions, locking, retries",
          },
          reason: "the change is below the size threshold for a plan",
          summary: "",
          risks: [],
        }}
      />,
    );
    await user.click(screen.getByText("Review plan: none"));
    expect(
      screen.getByText("Security and correctness reviewed on claude-opus-5-5: its changes involve transactions, locking, retries."),
    ).toBeVisible();
  });

  it("shows nothing for runs from before plans", () => {
    const { container } = render(<ReviewPlan plan={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});
