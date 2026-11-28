// The feature workspace: a switcher above the feature page and its PRs' pages, the tab each PR
// was left on, and the address parameters a link into a PR page can carry. Pure apart from
// the sessionStorage helpers, so it is unit-tested.

import { SEVERITY_ORDER } from "./format";
import type { Severity, Side } from "../types";

export const PR_TABS = [
  "overview",
  "assessment",
  "changes",
  "chat",
  "review",
  "follow-up",
  "diagram",
  "probe",
] as const;
export type PrTab = (typeof PR_TABS)[number];

export function isPrTab(value: unknown): value is PrTab {
  return typeof value === "string" && (PR_TABS as readonly string[]).includes(value);
}

/** What a link into a PR page asks for, read from its address. */
export interface PageParams {
  tab: PrTab | null;
  /** Open the first finding of this severity (the list's severity badges). */
  severity: Severity | null;
  /** Open this finding (the feature page's findings). */
  finding: number | null;
  /** Open the diff here (the feature's diagram). */
  focus: { path: string; side: Side; line: number | null } | null;
}

function positive(raw: string | null): number | null {
  if (raw === null || !/^\d+$/.test(raw)) return null;
  const value = Number(raw);
  return value > 0 ? value : null;
}

export function parsePageParams(search: string): PageParams {
  const params = new URLSearchParams(search);
  const tab = params.get("tab");
  const severity = params.get("severity");
  const path = params.get("path");
  return {
    tab: isPrTab(tab) ? tab : null,
    severity: severity !== null && (SEVERITY_ORDER as readonly string[]).includes(severity) ? (severity as Severity) : null,
    finding: positive(params.get("finding")),
    focus: path
      ? { path, side: params.get("side") === "LEFT" ? "LEFT" : "RIGHT", line: positive(params.get("line")) }
      : null,
  };
}

/** The tab a PR page opens on: what the link asked for, else what it needs to show. */
export function initialTab(params: PageParams): PrTab {
  if (params.tab) return params.tab;
  if (params.focus) return "changes";
  if (params.severity !== null || params.finding !== null) return "assessment";
  return "overview";
}

/** A link to a PR page opening a finding, or the diff at a location. */
export function findingHref(prId: number, findingId: number): string {
  return `/prs/${prId}?finding=${findingId}`;
}

export function codeHref(prId: number, path: string, line: number, side: Side): string {
  const params = new URLSearchParams({ path, line: String(line), side });
  return `/prs/${prId}?${params.toString()}`;
}

// The tab each PR was last left on, per browser tab, so switching between a feature's PRs
// comes back to where you were.
const TABS_KEY = "assay-pr-tabs";

export function parseTabs(raw: string | null): Record<number, PrTab> {
  try {
    const saved: unknown = raw === null ? {} : JSON.parse(raw);
    if (typeof saved !== "object" || saved === null || Array.isArray(saved)) return {};
    const out: Record<number, PrTab> = {};
    for (const [key, value] of Object.entries(saved)) {
      if (/^\d+$/.test(key) && isPrTab(value)) out[Number(key)] = value;
    }
    return out;
  } catch {
    return {};
  }
}

function loadTabs(): Record<number, PrTab> {
  try {
    return parseTabs(sessionStorage.getItem(TABS_KEY));
  } catch {
    return {};
  }
}

export function rememberTab(prId: number, tab: PrTab): void {
  try {
    sessionStorage.setItem(TABS_KEY, JSON.stringify({ ...loadTabs(), [prId]: tab }));
  } catch {
    // Storage blocked: the switcher opens each PR on its overview.
  }
}

/** Where the switcher takes you for a PR: the tab you left it on, if any. */
export function switcherHref(prId: number, tabs: Record<number, PrTab> = loadTabs()): string {
  const tab = tabs[prId];
  return tab && tab !== "overview" ? `/prs/${prId}?tab=${tab}` : `/prs/${prId}`;
}

/** The entry `step` places along from `current`, staying at either end. */
export function stepIndex(count: number, current: number, step: number): number {
  return Math.max(0, Math.min(count - 1, current + step));
}
