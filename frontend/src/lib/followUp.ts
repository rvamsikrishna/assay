import type {
  CommentStatus,
  FollowUpBrief,
  FollowUpCounts,
  FollowUpJobStatus,
  FollowUpView,
  PointVerdict,
  PostedThreadView,
  ReplyVerdict,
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

export const VERDICT_LABELS: Record<ReplyVerdict, string> = {
  reply_holds: "The reply holds",
  comment_stands: "Your comment stands",
  partly: "Partly right: your call",
  failed: "Could not check the reply",
};

export const VERDICT_TONES: Record<ReplyVerdict, Tone> = {
  reply_holds: "ok",
  comment_stands: "warn",
  partly: "info",
  failed: "muted",
};

export const POINT_LABELS: Record<PointVerdict, string> = {
  holds: "holds",
  does_not_hold: "does not hold",
  unclear: "unclear",
};

export const POINT_TONES: Record<PointVerdict, Tone> = { holds: "warn", does_not_hold: "ok", unclear: "muted" };

export const JOB_LABELS: Record<FollowUpJobStatus, string> = {
  queued: "Waiting to start…",
  analysing: "Analysing the new commits first…",
  running: "Reading the replies and checking them…",
  done: "Done",
  failed: "Failed",
};

export function jobBusy(status: FollowUpJobStatus | null | undefined): boolean {
  return status === "queued" || status === "running" || status === "analysing";
}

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

/** Your reply waiting to go out in this thread, if any. */
export function waitingReply(thread: PostedThreadView): PostedThreadView["my_replies"][number] | null {
  return thread.my_replies.find((r) => r.state === "selected") ?? null;
}

/** What the reply box starts with: your saved reply, else the model's suggestion. */
export function replyStart(thread: PostedThreadView): string {
  return waitingReply(thread)?.body ?? thread.reply_check?.suggested_reply ?? "";
}

/** Replies waiting to go out with the next post, across the PR. */
export function pendingReplies(view: FollowUpView): number {
  return view.comments.filter((c) => waitingReply(c) !== null).length;
}

/** What a preview depends on from the follow-up: the replies waiting to go out. */
export function replyKey(view: FollowUpView): [number, string][] {
  return view.comments.flatMap((c) => {
    const waiting = waitingReply(c);
    return waiting ? [[c.id, waiting.body] as [number, string]] : [];
  });
}
