import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { makeDetail } from "../test-fixtures";
import { FocusNote } from "./FocusNote";

const pr = makeDetail().pr;

describe("FocusNote", () => {
  it("saves your note for the PR and says when it applies", async () => {
    const user = userEvent.setup();
    const save = vi.spyOn(api, "setReviewNote").mockResolvedValue({ review_note: "Check SQL." });
    const changed = vi.fn();
    const { rerender } = render(<FocusNote pr={pr} onChanged={changed} />);
    expect(screen.getByText("(none)", { exact: false })).toBeInTheDocument();
    await user.click(screen.getByText("Focus for the reviewers"));
    await user.type(screen.getByLabelText("Focus note for this PR"), "Check SQL.");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(save).toHaveBeenCalledWith(pr.id, "Check SQL.");
    expect(changed).toHaveBeenCalled();
    rerender(<FocusNote pr={{ ...pr, review_note: "Check SQL." }} onChanged={changed} />);
    expect(await screen.findByText("Saved. Re-analyse to use it.")).toBeInTheDocument();
  });

  it("shows the feature's note and errors", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "setReviewNote").mockRejectedValue(new Error("too long"));
    const feature = {
      id: 4,
      label: "Refunds",
      kind: "feature" as const,
      member_count: 2,
      note: "Refunds stay idempotent.",
    };
    render(<FocusNote pr={{ ...pr, feature }} onChanged={vi.fn()} />);
    expect(screen.getByText("Refunds stay idempotent.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Focus note for this PR"), "x");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("too long")).toBeInTheDocument();
  });
});
