import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeDetail } from "../test-fixtures";
import { Overview } from "./Overview";

describe("Overview", () => {
  it("shows why, how and a reading order that opens files", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    render(<Overview detail={makeDetail()} onOpenFile={open} />);
    expect(screen.getByText("Lets clients sort orders.")).toBeInTheDocument();
    expect(screen.getByText("Reads a sort parameter.")).toBeInTheDocument();
    expect(screen.getByRole("listitem")).toHaveTextContent("api.py — Adds sorting.");
    expect(screen.getByText("Not reviewed: package-lock.json (lock file)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "api.py" }));
    expect(open).toHaveBeenCalledWith("api.py");
  });

  it("says why there is no explanation", () => {
    const failed = makeDetail({ explanation: { why: "", how: "", walkthrough: [], error: "rate limited" } });
    render(<Overview detail={failed} onOpenFile={vi.fn()} />);
    expect(screen.getByText("No explanation: rate limited")).toBeInTheDocument();
  });

  it("handles runs from before explanations existed", () => {
    render(<Overview detail={makeDetail({ explanation: null })} onOpenFile={vi.fn()} />);
    expect(screen.getByText("This analysis has no explanation. Re-analyse to get one.")).toBeInTheDocument();
  });

  it("waits for a finished assessment", () => {
    render(<Overview detail={makeDetail({ done_run: null })} onOpenFile={vi.fn()} />);
    expect(screen.getByText("No finished assessment yet.")).toBeInTheDocument();
  });
});
