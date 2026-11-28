import { describe, expect, it } from "vitest";

import { makeThread } from "../test-fixtures";
import type { FollowUpBrief, FollowUpView } from "../types";
import {
  breakdown,
  followUpSummary,
  jobBusy,
  pendingReplies,
  remainingLabel,
  replyKey,
  replyStart,
  waitingReply,
} from "./followUp";

const counts = {
  posted: 7,
  remaining: 2,
  fixed: 4,
  open: 1,
  changed: 1,
  waiting: 0,
  settled: 1,
  replies_waiting: 0,
  replies_unchecked: 0,
};

function view(comments: FollowUpView["comments"]): FollowUpView {
  return { status: null, counts, readiness: null, new_since_review: [], comments, points: [] };
}

describe("remainingLabel", () => {
  it("counts what is left, or says everything is done", () => {
    expect(remainingLabel(counts)).toBe("2 of 7 remaining");
    expect(remainingLabel({ posted: 3, remaining: 0 })).toBe("All 3 fixed or settled");
  });
});

describe("followUpSummary", () => {
  it("adds replies waiting", () => {
    const brief: FollowUpBrief = { ...counts, status: null };
    expect(followUpSummary(brief)).toBe("2 of 7 remaining");
    expect(followUpSummary({ ...brief, replies_waiting: 1 })).toBe("2 of 7 remaining · 1 reply waiting");
    expect(followUpSummary({ ...brief, replies_waiting: 2 })).toBe("2 of 7 remaining · 2 replies waiting");
  });
});

describe("breakdown", () => {
  it("lists the statuses that are not zero, done ones first", () => {
    expect(breakdown(counts)).toBe("4 fixed · 1 settled · 1 still open · 1 code changed");
  });
});

describe("jobBusy", () => {
  it("is busy until done or failed", () => {
    expect(jobBusy("queued")).toBe(true);
    expect(jobBusy("analysing")).toBe(true);
    expect(jobBusy("running")).toBe(true);
    expect(jobBusy("done")).toBe(false);
    expect(jobBusy("failed")).toBe(false);
    expect(jobBusy(null)).toBe(false);
  });
});

describe("replies", () => {
  const suggested = makeThread({
    reply_check: {
      verdict: "comment_stands",
      reason: "Still there.",
      suggested_reply: "It still reaches the query.",
      reply_id: 9,
      head_sha: "b",
      checked_at: "",
    },
  });
  const saved = makeThread({
    id: 2,
    my_replies: [
      { id: 5, body: "Posted before.", state: "posted", html_url: "", posted_at: null },
      { id: 6, body: "Mine.", state: "selected", html_url: "", posted_at: null },
    ],
  });

  it("starts the box with your saved reply, else the suggestion", () => {
    expect(replyStart(suggested)).toBe("It still reaches the query.");
    expect(replyStart(saved)).toBe("Mine.");
    expect(replyStart(makeThread())).toBe("");
    expect(waitingReply(saved)?.id).toBe(6);
    expect(waitingReply(suggested)).toBeNull();
  });

  it("counts and keys the replies waiting to go out", () => {
    expect(pendingReplies(view([suggested, saved]))).toBe(1);
    expect(replyKey(view([suggested, saved]))).toEqual([[2, "Mine."]]);
  });
});
