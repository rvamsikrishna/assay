// Filtering and ordering of the dashboard list. Pure functions, so the rules are unit-tested.

import type { Priority, PrSummary, Verdict } from "../types";

export type VerdictFilter = "all" | Verdict | "none";
export type StatusFilter = "todo" | "all" | "done" | "ignored";
export type SortKey = "risk" | "updated" | "repo" | "priority";
/** The PR's state on GitHub. "open" includes drafts, as on GitHub; "draft" is only those. */
export type StateFilter = "open" | "draft" | "merged" | "closed" | "all";

export interface ListFilters {
  text: string;
  verdict: VerdictFilter;
  status: StatusFilter;
  state: StateFilter;
  /** One of your tags, or "" for any. */
  tag: string;
  /** The org or user that owns the repository, or "" for any. */
  owner: string;
}

export const DEFAULT_FILTERS: ListFilters = { text: "", verdict: "all", status: "todo", state: "open", tag: "", owner: "" };

/** Statuses meaning your review is out the door. */
const REVIEWED = new Set(["posted", "approved", "changes_requested"]);

export function matches(pr: PrSummary, filters: ListFilters): boolean {
  const needle = filters.text.trim().toLowerCase();
  if (
    needle &&
    !pr.title.toLowerCase().includes(needle) &&
    !pr.repo.toLowerCase().includes(needle) &&
    !pr.author.toLowerCase().includes(needle) &&
    !`${pr.repo}#${pr.number}`.toLowerCase().includes(needle) &&
    !(pr.feature?.label.toLowerCase().includes(needle) ?? false)
  ) {
    return false;
  }
  if (filters.verdict === "none" ? pr.verdict !== null : filters.verdict !== "all" && pr.verdict !== filters.verdict) {
    return false;
  }
  if (!inState(pr, filters.state)) return false;
  if (filters.tag && !pr.tags.includes(filters.tag)) return false;
  if (filters.owner && repoOwner(pr.repo) !== filters.owner) return false;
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

function inState(pr: PrSummary, state: StateFilter): boolean {
  switch (state) {
    case "open":
      return pr.state === "open";
    case "draft":
      return pr.state === "open" && pr.draft;
    case "merged":
    case "closed":
      return pr.state === state;
    case "all":
      return true;
  }
}

export const STATE_FILTERS: readonly StateFilter[] = ["open", "draft", "merged", "closed", "all"];

/**
 * How many PRs each state would show with the other filters as they are, so a merged PR the
 * default view hides still shows up as a count next to "Merged".
 */
export function stateCounts(prs: readonly PrSummary[], filters: ListFilters): Record<StateFilter, number> {
  const rest = { ...filters, state: "all" as const };
  const passing = prs.filter((pr) => matches(pr, rest));
  const counts = { open: 0, draft: 0, merged: 0, closed: 0, all: 0 };
  for (const state of STATE_FILTERS) {
    counts[state] = passing.filter((pr) => inState(pr, state)).length;
  }
  return counts;
}

/** The org or user part of "owner/name". */
export function repoOwner(repo: string): string {
  return repo.split("/", 1)[0] ?? repo;
}

/**
 * Every owner in the list, alphabetically, with how many of its PRs pass the other filters,
 * so the counts say what picking that owner would show.
 */
export function ownerCounts(prs: readonly PrSummary[], filters: ListFilters): { owner: string; count: number }[] {
  const counts = new Map<string, number>();
  const rest = { ...filters, owner: "" };
  for (const pr of prs) {
    const owner = repoOwner(pr.repo);
    counts.set(owner, (counts.get(owner) ?? 0) + (matches(pr, rest) ? 1 : 0));
  }
  return [...counts]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([owner, count]) => ({ owner, count }));
}

export const PRIORITY_ORDER: readonly Priority[] = ["urgent", "high", "normal", "low"];

function compare(a: PrSummary, b: PrSummary, key: SortKey): number {
  if (key === "priority") {
    // Your priority, then the earliest due date (none last), then risk.
    const byPriority = PRIORITY_ORDER.indexOf(a.priority) - PRIORITY_ORDER.indexOf(b.priority);
    if (byPriority !== 0) return byPriority;
    const byDue = (a.due_on ?? "9999").localeCompare(b.due_on ?? "9999");
    if (byDue !== 0) return byDue;
    return compare(a, b, "risk");
  }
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

// The filters and sort outlive the page: opening a PR and coming back keeps them (per tab).
const VIEW_KEY = "assay-pr-list";
const VERDICTS: readonly VerdictFilter[] = ["all", "needs_changes", "careful_look", "safe", "none"];
const STATUSES: readonly StatusFilter[] = ["todo", "all", "done", "ignored"];
const SORTS: readonly SortKey[] = ["risk", "updated", "repo", "priority"];

export interface ListView {
  filters: ListFilters;
  sort: SortKey;
}

export const DEFAULT_VIEW: ListView = { filters: DEFAULT_FILTERS, sort: "risk" };

/** A saved view, field by field: anything missing or unknown falls back to the default. */
export function parseListView(raw: string | null): ListView {
  let saved: unknown;
  try {
    saved = raw === null ? null : JSON.parse(raw);
  } catch {
    return DEFAULT_VIEW;
  }
  if (typeof saved !== "object" || saved === null) return DEFAULT_VIEW;
  const { filters, sort } = saved as {
    // openOnly is the checkbox that "state" replaced; a view saved before then still reads.
    filters?: Partial<Record<keyof ListFilters | "openOnly", unknown>>;
    sort?: unknown;
  };
  const f = filters ?? {};
  const pick = <T>(value: unknown, allowed: readonly T[], fallback: T): T =>
    allowed.includes(value as T) ? (value as T) : fallback;
  return {
    filters: {
      text: typeof f.text === "string" ? f.text : DEFAULT_FILTERS.text,
      verdict: pick(f.verdict, VERDICTS, DEFAULT_FILTERS.verdict),
      status: pick(f.status, STATUSES, DEFAULT_FILTERS.status),
      state:
        f.state === undefined && typeof f.openOnly === "boolean"
          ? f.openOnly
            ? "open"
            : "all"
          : pick(f.state, STATE_FILTERS, DEFAULT_FILTERS.state),
      tag: typeof f.tag === "string" ? f.tag : DEFAULT_FILTERS.tag,
      owner: typeof f.owner === "string" ? f.owner : DEFAULT_FILTERS.owner,
    },
    sort: pick(sort, SORTS, DEFAULT_VIEW.sort),
  };
}

export function loadListView(): ListView {
  try {
    return parseListView(sessionStorage.getItem(VIEW_KEY));
  } catch {
    return DEFAULT_VIEW;
  }
}

export function saveListView(view: ListView): void {
  try {
    sessionStorage.setItem(VIEW_KEY, JSON.stringify(view));
  } catch {
    // Storage blocked: the view just won't be remembered.
  }
}

export type DueState = "overdue" | "today" | "upcoming";

/** Where a due date stands against today (both YYYY-MM-DD, local time). */
export function dueState(dueOn: string | null, today: string): DueState | null {
  if (dueOn === null) return null;
  if (dueOn < today) return "overdue";
  return dueOn === today ? "today" : "upcoming";
}

/** "by Fri 22 Nov" (the year only when it is not this year's), "due today", or "overdue since …". */
export function dueLabel(dueOn: string, today: string): string {
  const [y = 0, m = 1, d = 1] = dueOn.split("-").map(Number);
  const day = new Date(y, m - 1, d);
  const sameYear = dueOn.slice(0, 4) === today.slice(0, 4);
  const weekday = day.toLocaleDateString("en-GB", { weekday: "short" });
  const date = day.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    ...(sameYear ? {} : { year: "numeric" }),
  });
  const text = `${weekday} ${date}`;
  const state = dueState(dueOn, today);
  if (state === "today") return "due today";
  return state === "overdue" ? `overdue since ${text}` : `by ${text}`;
}

/** Today in local time as YYYY-MM-DD, the format of a date input and of due_on. */
export function localToday(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}
