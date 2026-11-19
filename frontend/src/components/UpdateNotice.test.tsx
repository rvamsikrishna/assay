import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeUpdate } from "../test-fixtures";
import { UpdateNotice } from "./UpdateNotice";

describe("UpdateNotice", () => {
  it("lists the new commits and the files that change, and re-analyses", async () => {
    const user = userEvent.setup();
    const reanalyse = vi.fn();
    render(<UpdateNotice update={makeUpdate()} working={false} onReanalyse={reanalyse} />);
    expect(screen.getByText("2 new commits since this analysis: 1 file in the PR changes differently.")).toBeInTheDocument();
    expect(screen.getByText("aaaaaaa → bbbbbbb")).toBeInTheDocument();
    expect(screen.getByText("Files that change differently (1)")).toBeInTheDocument();
    expect(screen.getByText("api.py")).toBeInTheDocument();
    expect(screen.getByText("New commits (2)")).toBeInTheDocument();
    expect(screen.getByText(/Validate sort/)).toBeInTheDocument();
    expect(screen.queryByText(/Range-diff/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Re-analyse at the new head" }));
    expect(reanalyse).toHaveBeenCalledOnce();
  });

  it("shows the range-diff of a force-push", () => {
    const update = makeUpdate({
      kind: "force_push",
      range_diff_counts: { unchanged: 1, changed: 1, added: 0, removed: 0 },
      range_diff: {
        counts: { unchanged: 1, changed: 1, added: 0, removed: 0 },
        pairs: [
          ["unchanged", "First"],
          ["changed", "Second"],
        ],
        text: "1:  1111111 = 1:  aaaaaaa First\n2:  2222222 ! 2:  bbbbbbb Second\n",
        truncated: true,
      },
    });
    render(<UpdateNotice update={update} working={false} onReanalyse={vi.fn()} />);
    expect(screen.getByText("Commits now in the PR (2)")).toBeInTheDocument();
    expect(screen.getByText("Range-diff: Commits: 1 unchanged, 1 changed (output shortened)")).toBeInTheDocument();
    expect(screen.getByText(/2222222 ! 2:/)).toBeInTheDocument();
  });

  it("says when only some files are listed, and disables re-analysis while one runs", () => {
    render(
      <UpdateNotice update={makeUpdate({ file_count: 250, commits: [], commit_count: 0 })} working onReanalyse={vi.fn()} />,
    );
    expect(screen.getByText("Files that change differently (250, first 1 shown)")).toBeInTheDocument();
    expect(screen.queryByText(/New commits/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Analysing…" })).toBeDisabled();
  });
});
