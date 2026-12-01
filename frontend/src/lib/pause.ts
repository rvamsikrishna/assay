// A paused analysis: the plan's usage limit stopped it, and it carries on by itself after the reset.

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const DAY_MS = 24 * 60 * 60 * 1000;

function clock(at: Date): string {
  return `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
}

function dayNumber(at: Date): number {
  return Math.round(new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime() / DAY_MS);
}

/**
 * When a paused run carries on, on the reader's clock: "15:20" today, "15:20 tomorrow", "Mon 15:20"
 * within the week, else the date. "the reset" when the time cannot be read.
 */
export function resumeTime(until: string, now: Date = new Date()): string {
  const at = new Date(until);
  if (Number.isNaN(at.getTime())) return "the reset";
  const days = dayNumber(at) - dayNumber(now);
  if (days <= 0) return clock(at);
  if (days === 1) return `${clock(at)} tomorrow`;
  if (days < 7) return `${DAYS[at.getDay()] ?? ""} ${clock(at)}`;
  return `${String(at.getDate())}/${String(at.getMonth() + 1)} ${clock(at)}`;
}

/** The notice on the PR page. */
export function pausedMessage(until: string, now: Date = new Date()): string {
  return `Paused until ${resumeTime(until, now)}: usage limit reached. It carries on by itself.`;
}

/** The short form, for the run's state in lists and the live run view. */
export function pausedLabel(until: string | null | undefined, now: Date = new Date()): string {
  return until ? `Paused until ${resumeTime(until, now)}` : "Paused";
}
