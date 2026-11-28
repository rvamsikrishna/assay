import type {
  CommentStatus,
  FollowUpBrief,
  FollowUpCounts,
  PointVerdict,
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

export const POINT_LABELS: Record<PointVerdict, string> = {
  holds: "holds",
  does_not_hold: "does not hold",
  unclear: "unclear",
};

export const POINT_TONES: Record<PointVerdict, Tone> = { holds: "warn", does_not_hold: "ok", unclear: "muted" };

function plural(count: number, word: string, many = `${word}s`): string {
  return `${count} ${count === 1 ? word : many}`;
}

/** "2 of 7 remaining", or "All 7 fixed or settled". */
export function remainingLabel(counts: Pick<FollowUpCounts, "posted" | "remaining">): string {
  if (counts.remaining === 0) return `All ${counts.posted} fixed or settled`;
  return `${counts.remaining} of ${counts.posted} remaining`;
}

/** The list's one-line summary of your posted comments. */
export function followUpSummary(brief: FollowUpBrief): string {
  const parts = [remainingLabel(brief)];
  if (brief.replies_waiting > 0) parts.push(`${plural(brief.replies_waiting, "reply", "replies")} waiting`);
  return parts.join(" · ");
}

/** The counts that are not zero, in the order the statuses run: "2 fixed · 1 still open". */
export function breakdown(counts: FollowUpCounts): string {
  const order: CommentStatus[] = ["fixed", "settled", "open", "changed", "waiting"];
  return order
    .filter((status) => counts[status] > 0)
    .map((status) => `${counts[status]} ${STATUS_LABELS[status]}`)
    .join(" · ");
}
