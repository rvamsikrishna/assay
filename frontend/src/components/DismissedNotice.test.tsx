import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { DismissedNotice } from "./DismissedNotice";

const finding = { id: 7, title: "Unused import" };

describe("DismissedNotice", () => {
  it("records why in one click", async () => {
    const user = userEvent.setup();
    const set = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    const onChanged = vi.fn();
    render(<DismissedNotice finding={finding} onChanged={onChanged} onClose={vi.fn()} />);
    expect(screen.getByRole("status")).toHaveTextContent("Dismissed Unused import. Why?");
    await user.click(screen.getByRole("button", { name: "Not worth raising" }));
    expect(set).toHaveBeenCalledWith(7, "dismissed", "not_worth_raising");
    expect(await screen.findByText(/Noted: not worth raising\./)).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Why it was dismissed" })).not.toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();
  });

  it("undoes the dismissal", async () => {
    const user = userEvent.setup();
    const set = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    const onClose = vi.fn();
    render(<DismissedNotice finding={finding} onChanged={vi.fn()} onClose={onClose} />);
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(set).toHaveBeenCalledWith(7, "open");
    expect(onClose).toHaveBeenCalled();
  });

  it("shows an error and stays", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "setFindingState").mockRejectedValue(new Error("offline"));
    const onClose = vi.fn();
    render(<DismissedNotice finding={finding} onChanged={vi.fn()} onClose={onClose} />);
    await user.click(screen.getByRole("button", { name: "Wrong" }));
    expect(await screen.findByText("offline")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onClose).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Close this notice" }));
    expect(onClose).toHaveBeenCalled();
  });
});
