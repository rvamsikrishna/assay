// Filtering and ordering of the dashboard list. Pure functions, so the rules are unit-tested.

import type { PrSummary, Verdict } from "../types";

export type VerdictFilter = "all" | Verdict | "none";
export type StatusFilter = "todo" | "all" | "done" | "ignored";
export type SortKey = "risk" | "updated" | "repo";

export interface ListFilters {
  text: string;
  verdict: VerdictFilter;
  status: StatusFilter;
  openOnly: boolean;
}

export const DEFAULT_FILTERS: ListFilters = { text: "", verdict: "all", status: "todo", openOnly: true };

/** Statuses meaning your review is out the door. */
const REVIEWED = new Set(["posted", "approved", "changes_requested"]);

export function matches(pr: PrSummary, filters: ListFilters): boolean {
  const needle = filters.text.trim().toLowerCase();
  if (
    needle &&
    !pr.title.toLowerCase().includes(needle) &&
    !pr.repo.toLowerCase().includes(needle) &&
    !pr.author.toLowerCase().includes(needle) &&
    !`${pr.repo}#${pr.number}`.toLowerCase().includes(needle)
  ) {
    return false;
  }
  if (filters.verdict === "none" ? pr.verdict !== null : filters.verdict !== "all" && pr.verdict !== filters.verdict) {
    return false;
  }
  if (filters.openOnly && pr.state !== "open") return false;
  switch (filters.status) {
    case "todo":
      return pr.my_status !== "ignored" && !REVIEWED.has(pr.my_status);
    case "done":
      return REVIEWED.has(pr.my_status);
    case "ignored":
      return pr.my_status === "ignored";
    case "all":
      return true;
  }
}

function compare(a: PrSummary, b: PrSummary, key: SortKey): number {
  if (key === "risk") {
    // Unscored (still running) PRs go last; ties fall back to the most recent.
    const diff = (b.risk_score ?? -1) - (a.risk_score ?? -1);
    if (diff !== 0) return diff;
  }
  if (key === "repo") {
    const byRepo = a.repo.localeCompare(b.repo) || a.number - b.number;
    if (byRepo !== 0) return byRepo;
  }
  return (b.updated_at ?? "").localeCompare(a.updated_at ?? "");
}

export function visiblePrs(prs: readonly PrSummary[], filters: ListFilters, sort: SortKey): PrSummary[] {
  return prs.filter((pr) => matches(pr, filters)).sort((a, b) => compare(a, b, sort));
}
