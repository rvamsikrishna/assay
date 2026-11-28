import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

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
};

function withFollowUp(view: Partial<FollowUpView>) {
  return makeDetail({
    follow_up: { counts: null, comments: [], ...view },
  });
}

const answered = makeThread({
  id: 7,
  status: "open",
  reason: "re-checked after new commits: still there",
});

describe("FollowUpPanel", () => {
  it("before anything is posted, says so", () => {
    render(<FollowUpPanel detail={withFollowUp({})} />);
    expect(screen.getByText(/Nothing posted yet/)).toBeInTheDocument();
  });

  it("counts what remains", () => {
    render(<FollowUpPanel detail={withFollowUp({ counts, comments: [answered] })} />);
    expect(screen.getByTestId("fu-remaining")).toHaveTextContent("2 of 3 remaining");
    expect(screen.getByText("1 fixed · 1 still open · 1 no change yet")).toBeInTheDocument();
  });

  it("shows each comment with where it stands", () => {
    render(<FollowUpPanel detail={withFollowUp({ counts, comments: [answered] })} />);
    const card = screen.getByTestId("fu-thread-7");
    expect(within(card).getByText("still open")).toBeInTheDocument();
    expect(within(card).getByText("re-checked after new commits: still there")).toBeInTheDocument();
  });
});
