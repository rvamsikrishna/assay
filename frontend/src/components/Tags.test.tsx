import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { makeDetail } from "../test-fixtures";
import { TagEditor } from "./Tags";

const pr = { ...makeDetail().pr, id: 5, tags: ["frontend"] };

describe("TagEditor", () => {
  it("adds a tag with Enter, normalised, and offers the tags in use", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listTags").mockResolvedValue([
      { tag: "frontend", count: 3 },
      { tag: "back merge", count: 1 },
    ]);
    const setTags = vi.spyOn(api, "setTags").mockResolvedValue({ tags: [] });
    const { container } = render(<TagEditor pr={pr} onChanged={vi.fn()} />);
    // Suggestions leave out the tags the PR already has.
    await vi.waitFor(() => {
      expect([...container.querySelectorAll("datalist option")].map((o) => o.getAttribute("value"))).toEqual([
        "back merge",
      ]);
    });
    await user.type(screen.getByLabelText("Add a tag"), "  Back   Merge {Enter}");
    expect(setTags).toHaveBeenCalledWith(5, ["frontend", "back merge"]);
    expect(screen.getByLabelText("Add a tag")).toHaveValue("");
  });

  it("removes a tag with its button or Backspace in the empty field", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listTags").mockResolvedValue([]);
    const setTags = vi.spyOn(api, "setTags").mockResolvedValue({ tags: [] });
    render(<TagEditor pr={{ ...pr, tags: ["frontend", "hotfix"] }} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Remove tag frontend" }));
    expect(setTags).toHaveBeenLastCalledWith(5, ["hotfix"]);
    await user.type(screen.getByLabelText("Add a tag"), "{Backspace}");
    expect(setTags).toHaveBeenLastCalledWith(5, ["frontend"]);
  });

  it("ignores repeats and stops at the limits", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listTags").mockResolvedValue([]);
    const setTags = vi.spyOn(api, "setTags").mockResolvedValue({ tags: [] });
    const full = Array.from({ length: 10 }, (_, i) => `t${String(i)}`);
    const { rerender } = render(<TagEditor pr={pr} onChanged={vi.fn()} />);
    await user.type(screen.getByLabelText("Add a tag"), "FRONTEND{Enter}");
    expect(setTags).not.toHaveBeenCalled();
    rerender(<TagEditor pr={{ ...pr, tags: full }} onChanged={vi.fn()} />);
    await user.type(screen.getByLabelText("Add a tag"), "one more{Enter}");
    expect(setTags).not.toHaveBeenCalled();
    expect(screen.getByText("A pull request takes at most 10 tags.")).toBeInTheDocument();
  });
});
