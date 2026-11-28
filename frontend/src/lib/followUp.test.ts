import { describe, expect, it } from "vitest";

import type { FollowUpBrief } from "../types";
import {
  breakdown,
  followUpSummary,
  jobBusy,
  remainingLabel,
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
