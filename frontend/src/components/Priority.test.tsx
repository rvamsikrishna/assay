import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { makeDetail } from "../test-fixtures";
import { PriorityFields } from "./Priority";

const pr = { ...makeDetail().pr, id: 7 };

describe("PriorityFields", () => {
  it("sets the priority and the review-by date", async () => {
    const user = userEvent.setup();
    const setPriority = vi.spyOn(api, "setPriority").mockResolvedValue({});
    const setDue = vi.spyOn(api, "setDue").mockResolvedValue({});
    const changed = vi.fn();
    render(<PriorityFields pr={pr} today="2026-11-20" onChanged={changed} />);

    await user.selectOptions(screen.getByLabelText("Priority"), "high");
    expect(setPriority).toHaveBeenCalledWith(7, "high");
    await user.type(screen.getByLabelText("Review by"), "2026-11-22");
    expect(setDue).toHaveBeenLastCalledWith(7, "2026-11-22");
    expect(changed).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Clear date" })).toBeNull();
  });

  it("shows when it is due and clears the date", async () => {
    const user = userEvent.setup();
    const setDue = vi.spyOn(api, "setDue").mockResolvedValue({});
    render(<PriorityFields pr={{ ...pr, due_on: "2026-11-18" }} today="2026-11-20" onChanged={vi.fn()} />);
    expect(screen.getByText("overdue since Wed 18 Nov")).toHaveClass("due-overdue");
    await user.click(screen.getByRole("button", { name: "Clear date" }));
    expect(setDue).toHaveBeenCalledWith(7, null);
  });

  it("says why a change was refused", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "setPriority").mockRejectedValue(new Error("server says no"));
    render(<PriorityFields pr={pr} today="2026-11-20" onChanged={vi.fn()} />);
    await user.selectOptions(screen.getByLabelText("Priority"), "low");
    expect(await screen.findByText("server says no")).toBeInTheDocument();
  });
});
