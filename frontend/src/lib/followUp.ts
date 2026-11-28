import type {
  CommentStatus,
  FollowUpBrief,
  FollowUpCounts,
} from "../types";

/** Where a posted comment stands, as the Follow-up tab says it. */
export const STATUS_LABELS: Record<CommentStatus, string> = {
  fixed: "fixed",
  open: "still open",
  changed: "code changed",
  waiting: "no change yet",
  settled: "settled",
};

export type Tone = "ok" | "warn" | "info" | "muted";

export const STATUS_TONES: Record<CommentStatus, Tone> = {
  fixed: "ok",
  settled: "ok",
  open: "warn",
  changed: "info",
  waiting: "muted",
};

/** "2 of 7 remaining", or "All 7 fixed or settled". */
export function remainingLabel(counts: Pick<FollowUpCounts, "posted" | "remaining">): string {
  if (counts.remaining === 0) return `All ${counts.posted} fixed or settled`;
  return `${counts.remaining} of ${counts.posted} remaining`;
}

/** The list's one-line summary of your posted comments. */
export function followUpSummary(brief: FollowUpBrief): string {
  return remainingLabel(brief);
}

/** The counts that are not zero, in the order the statuses run: "2 fixed · 1 still open". */
export function breakdown(counts: FollowUpCounts): string {
  const order: CommentStatus[] = ["fixed", "settled", "open", "changed", "waiting"];
  return order
    .filter((status) => counts[status] > 0)
    .map((status) => `${counts[status]} ${STATUS_LABELS[status]}`)
    .join(" · ");
}
