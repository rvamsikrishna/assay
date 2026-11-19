import type { IntakeStatus, PrUpdate } from "../types";

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** A short label for the dashboard: what happened to the PR since it was analysed. */
export function updateLabel(update: PrUpdate): string {
  switch (update.kind) {
    case "new_commits":
      return `${plural(update.commit_count, "new commit")}${update.commit_count_capped ? "+" : ""}`;
    case "force_push":
      return "Force-pushed";
    case "retargeted":
      return "Retargeted";
  }
}

/** One sentence for the PR page. */
export function updateSentence(update: PrUpdate): string {
  const files =
    update.file_count === 0
      ? "no file in the PR changes differently"
      : `${plural(update.file_count, "file")} in the PR ${update.file_count === 1 ? "changes" : "change"} differently`;
  switch (update.kind) {
    case "new_commits": {
      const commits = `${plural(update.commit_count, "new commit")}${update.commit_count_capped ? " or more" : ""}`;
      const base = update.base_moved ? ", including the base branch merged in" : "";
      return `${commits} since this analysis${base}: ${files}.`;
    }
    case "force_push":
      return `The branch was rewritten (rebased or force-pushed) since this analysis: ${files}.`;
    case "retargeted":
      return `The PR now merges into ${update.to_base_ref ?? "another branch"} instead of ${update.from_base_ref ?? "its old base"}: ${files}.`;
  }
}

/** "3 unchanged, 1 changed, 1 added" from a range-diff's counts; empty parts are left out. */
export function rangeDiffSummary(counts: Record<string, number>): string {
  const parts = (["unchanged", "changed", "added", "removed"] as const)
    .filter((key) => (counts[key] ?? 0) > 0)
    .map((key) => `${counts[key]} ${key}`);
  return parts.length > 0 ? `Commits: ${parts.join(", ")}` : "No commits to pair";
}

const SKIPPED: Record<string, string> = {
  known: "already here",
  draft: "draft",
  not_listed: "not in your list",
  no_token: "no token for the owner",
  later: "left for the next check",
};

/** One line on what the last intake did. */
export function intakeSummary(status: IntakeStatus): string {
  const when = new Date(status.checked_at).toLocaleString();
  const skipped = Object.entries(status.skipped)
    .filter(([, count]) => (count ?? 0) > 0)
    .map(([reason, count]) => `${count ?? 0} ${SKIPPED[reason] ?? reason}`);
  const added =
    status.added.length > 0 ? `added ${status.added.map((a) => `${a.repo}#${a.number}`).join(", ")}` : "added none";
  return `Last looked ${when}: ${plural(status.found, "request")}, ${added}${skipped.length > 0 ? ` (${skipped.join(", ")})` : ""}.`;
}
