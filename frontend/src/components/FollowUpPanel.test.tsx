import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { followUpApi } from "../api";
import { makeDetail, makeThread } from "../test-fixtures";
import type { FollowUpView } from "../types";
import { FollowUpPanel } from "./FollowUpPanel";

const counts = {
  posted: 3,
  remaining: 2,
  fixed: 1,
  open: 1,
  changed: 0,
  waiting: 1,
  settled: 0,
  replies_waiting: 1,
  replies_unchecked: 0,
};

function withFollowUp(view: Partial<FollowUpView>) {
  return makeDetail({
    follow_up: { status: null, counts: null, comments: [], points: [], ...view },
  });
}

const answered = makeThread({
  id: 7,
  status: "open",
  reason: "re-checked after new commits: still there",
  reply_waiting: true,
  replies: [
    {
      id: 90,
      author: "alice",
      body: "The value is validated upstream.",
      html_url: "",
      created_at: null,
      from_you: false,
    },
  ],
  reply_check: {
    verdict: "comment_stands",
    reason: "Nothing validates it before `api.py:6`.",
    suggested_reply: "I can't find that check; the value reaches the query as is.",
    reply_id: 90,
    head_sha: "b",
    checked_at: "2026-11-27T10:00:00Z",
  },
});

describe("FollowUpPanel", () => {
  it("before anything is posted, offers only your points", async () => {
    const user = userEvent.setup();
    const check = vi.spyOn(followUpApi, "checkPoints").mockResolvedValue({ id: 1 });
    const changed = vi.fn();
    render(<FollowUpPanel detail={withFollowUp({})} onChanged={changed} />);
    expect(screen.getByText(/Nothing posted yet/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Follow-up review" })).toBeNull();
    const button = screen.getByRole("button", { name: "Check these points" });
    expect(button).toBeDisabled();
    await user.type(screen.getByLabelText("Points to check"), "Is the empty list handled?");
    await user.click(button);
    expect(check).toHaveBeenCalledWith(1, "Is the empty list handled?");
    expect(changed).toHaveBeenCalled();
    expect(screen.getByLabelText("Points to check")).toHaveValue("");
  });

  it("counts what remains and starts the follow-up", async () => {
    const user = userEvent.setup();
    const start = vi.spyOn(followUpApi, "start").mockResolvedValue({ status: {} });
    render(
      <FollowUpPanel
        detail={withFollowUp({ counts, comments: [answered], status: { status: "done", checked: 1, cost_usd: 0.04 } })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.getByTestId("fu-remaining")).toHaveTextContent("2 of 3 remaining");
    expect(screen.getByText("1 fixed · 1 still open · 1 no change yet")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Done · 1 reply checked · $0.040");
    await user.click(screen.getByRole("button", { name: "Follow-up review" }));
    expect(start).toHaveBeenCalledWith(1);
  });

  it("is busy while the follow-up runs", () => {
    render(
      <FollowUpPanel
        detail={withFollowUp({ counts, status: { status: "analysing" } })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Following up…" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Analysing the new commits first…");
  });

  it("shows the thread and the model's reading", () => {
    render(<FollowUpPanel detail={withFollowUp({ counts, comments: [answered] })} onChanged={vi.fn()} />);
    const card = screen.getByTestId("fu-thread-7");
    expect(within(card).getByText("still open")).toBeInTheDocument();
    expect(within(card).getByText("reply waiting")).toBeInTheDocument();
    expect(within(card).getByText("The value is validated upstream.")).toBeInTheDocument();
    expect(within(card).getByTestId("reply-check")).toHaveTextContent("Your comment stands");
  });

  it("lists checked points with their results", () => {
    render(
      <FollowUpPanel
        detail={withFollowUp({
          points: [
            {
              id: 2,
              run_id: 1,
              text: "count\nsort",
              status: "done",
              results: [
                { point: 1, text: "count", verdict: "holds", reason: "Reads every row.", finding_id: 5 },
                { point: 2, text: "sort", verdict: "does_not_hold", reason: "Checked in api.py.", finding_id: null },
              ],
              error: null,
              cost_usd: 0.1,
              created_at: "2026-11-27T10:00:00Z",
              finished_at: "2026-11-27T10:01:00Z",
            },
            {
              id: 1,
              run_id: 1,
              text: "old",
              status: "failed",
              results: [],
              error: "the answer did not match the schema",
              cost_usd: 0,
              created_at: "2026-11-27T09:00:00Z",
              finished_at: null,
            },
          ],
        })}
        onChanged={vi.fn()}
      />,
    );
    const done = screen.getByTestId("points-2");
    expect(within(done).getByText("holds")).toBeInTheDocument();
    expect(within(done).getByText("does not hold")).toBeInTheDocument();
    expect(within(done).getByText(/Added as a finding/)).toBeInTheDocument();
    expect(screen.getByTestId("points-1")).toHaveTextContent("Could not check: the answer did not match the schema");
  });

  it("shows an error from the server", async () => {
    const user = userEvent.setup();
    vi.spyOn(followUpApi, "start").mockRejectedValue(new Error("pull request not found"));
    render(<FollowUpPanel detail={withFollowUp({ counts })} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Follow-up review" }));
    expect(await screen.findByText("pull request not found")).toBeInTheDocument();
  });
});
