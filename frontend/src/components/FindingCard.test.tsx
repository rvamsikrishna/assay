import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { makeFinding } from "../test-fixtures";
import { FindingCard } from "./FindingCard";

describe("FindingCard", () => {
  it("shows the finding and its location", async () => {
    const user = userEvent.setup();
    const show = vi.fn();
    const finding = makeFinding();
    render(<FindingCard finding={finding} onChanged={vi.fn()} onShowInDiff={show} />);
    expect(screen.getByText("Callers can inject SQL.")).toBeInTheDocument();
    expect(screen.getByText("allow-list").tagName).toBe("STRONG");
    expect(screen.getByText("sort comes from the query string")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "api.py:6" }));
    expect(show).toHaveBeenCalledWith(finding);
  });

  it("collapses speculative findings and flags unanchored ones", () => {
    render(
      <FindingCard
        finding={makeFinding({ confidence: "speculative", anchor_status: "unanchored", in_diff: false })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.queryByText("Callers can inject SQL.")).toBeNull();
    expect(screen.getByText(/unanchored: quoted code not found/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "SQL injection through sort" })).toHaveAttribute("aria-expanded", "false");
  });

  it("dismisses and reopens", async () => {
    const user = userEvent.setup();
    const spy = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    const onChanged = vi.fn();
    const { rerender } = render(<FindingCard finding={makeFinding()} onChanged={onChanged} />);
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(spy).toHaveBeenLastCalledWith(1, "dismissed");
    rerender(<FindingCard finding={makeFinding({ state: "dismissed" })} onChanged={onChanged} />);
    await user.click(screen.getByRole("button", { name: "Reopen" }));
    expect(spy).toHaveBeenLastCalledWith(1, "open");
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it("reports failures", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "setFindingState").mockRejectedValue(new Error("offline"));
    render(<FindingCard finding={makeFinding()} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });

  it("marks findings outside the diff", () => {
    render(<FindingCard finding={makeFinding({ in_diff: false })} onChanged={vi.fn()} />);
    expect(screen.getByText(/outside the diff/)).toBeInTheDocument();
  });
});
