import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { PausedNotice } from "./PausedNotice";

// Later today, so the notice shows the time alone.
const UNTIL = new Date(new Date().setHours(23, 50, 0, 0)).toISOString();

describe("PausedNotice", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("says when the analysis carries on", () => {
    render(<PausedNotice prId={4} runId={9} until={UNTIL} onCancelled={vi.fn()} />);
    expect(screen.getByRole("status")).toHaveTextContent("Paused until 23:50: usage limit reached. It carries on by itself.");
  });

  it("cancels it", async () => {
    const user = userEvent.setup();
    const cancel = vi.spyOn(api, "cancelRun").mockResolvedValue({ status: "cancelled" });
    const cancelled = vi.fn();
    render(<PausedNotice prId={4} runId={9} until={UNTIL} onCancelled={cancelled} />);
    await user.click(screen.getByRole("button", { name: "Cancel analysis" }));
    expect(cancel).toHaveBeenCalledWith(4, 9);
    await vi.waitFor(() => {
      expect(cancelled).toHaveBeenCalled();
    });
  });

  it("shows a refused cancel", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "cancelRun").mockRejectedValue(new Error("this analysis is not paused"));
    const cancelled = vi.fn();
    render(<PausedNotice prId={4} runId={9} until={UNTIL} onCancelled={cancelled} />);
    await user.click(screen.getByRole("button", { name: "Cancel analysis" }));
    expect(await screen.findByText("this analysis is not paused")).toBeInTheDocument();
    expect(cancelled).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Cancel analysis" })).toBeEnabled();
  });
});
