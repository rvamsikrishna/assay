// Features on the dashboard: the PRs of one feature listed together under one row. Pure, so
// the grouping and the totals are unit-tested.

import type { FeatureBrief, PrSummary, Severity, Verdict } from "../types";

export type ListRow =
  | { kind: "pr"; pr: PrSummary; inFeature: boolean }
  | {
      kind: "feature";
      feature: FeatureBrief;
      prs: PrSummary[];
      expanded: boolean;
    };

/**
 * The list with each feature's visible PRs under one feature row, placed where its first PR
 * would be in the sorted list. A feature's PRs follow its row unless you closed it; a PR on
 * its own is a row of its own, as before.
 */
export function groupRows(prs: readonly PrSummary[], closed: ReadonlySet<number>): ListRow[] {
  const byFeature = new Map<number, PrSummary[]>();
  for (const pr of prs) {
    if (pr.feature) byFeature.set(pr.feature.id, [...(byFeature.get(pr.feature.id) ?? []), pr]);
  }
  const rows: ListRow[] = [];
  const placed = new Set<number>();
  for (const pr of prs) {
    if (!pr.feature) {
      rows.push({ kind: "pr", pr, inFeature: false });
      continue;
    }
    const id = pr.feature.id;
    if (placed.has(id)) continue;
    placed.add(id);
    const members = byFeature.get(id) ?? [pr];
    const open = !closed.has(id);
    rows.push({
      kind: "feature",
      feature: pr.feature,
      prs: members,
      expanded: open,
    });
    if (open)
      rows.push(
        ...members.map((member) => ({
          kind: "pr" as const,
          pr: member,
          inFeature: true,
        })),
      );
  }
  return rows;
}

const VERDICT_RANK: Record<Verdict, number> = {
  needs_changes: 0,
  careful_look: 1,
  safe: 2,
};

export interface FeatureTotals {
  risk: number | null;
  /** The worst verdict among the PRs that have one. */
  verdict: Verdict | null;
  severity: Partial<Record<Severity, number>>;
  additions: number;
  deletions: number;
  analysed: number;
  running: number;
  needsChanges: number;
}

export function featureTotals(prs: readonly PrSummary[]): FeatureTotals {
  const severity: Partial<Record<Severity, number>> = {};
  for (const pr of prs) {
    for (const [name, count] of Object.entries(pr.severity_counts) as [Severity, number][]) {
      severity[name] = (severity[name] ?? 0) + count;
    }
  }
  const verdicts = prs.map((pr) => pr.verdict).filter((v): v is Verdict => v !== null);
  const scores = prs.map((pr) => pr.risk_score).filter((s): s is number => s !== null);
  return {
    risk: scores.length > 0 ? Math.max(...scores) : null,
    verdict: verdicts.length > 0 ? verdicts.reduce((a, b) => (VERDICT_RANK[a] <= VERDICT_RANK[b] ? a : b)) : null,
    severity,
    additions: prs.reduce((sum, pr) => sum + pr.additions, 0),
    deletions: prs.reduce((sum, pr) => sum + pr.deletions, 0),
    analysed: prs.filter((pr) => pr.verdict !== null).length,
    running: prs.filter((pr) => pr.run !== null && ["queued", "running", "waiting", "paused"].includes(pr.run.status)).length,
    needsChanges: prs.filter((pr) => pr.verdict === "needs_changes").length,
  };
}

/** "2 of 3 analysed · 1 running · 1 needs changes". */
export function featureStatus(totals: FeatureTotals, count: number): string {
  const parts = [`${totals.analysed} of ${count} analysed`];
  if (totals.running > 0) parts.push(`${totals.running} running`);
  if (totals.needsChanges > 0) parts.push(`${totals.needsChanges} need${totals.needsChanges === 1 ? "s" : ""} changes`);
  return parts.join(" · ");
}

// Which features you closed on the dashboard, per tab; the others are open.
const CLOSED_KEY = "assay-closed-features";

export function parseClosed(raw: string | null): Set<number> {
  try {
    const saved: unknown = raw === null ? [] : JSON.parse(raw);
    return new Set(Array.isArray(saved) ? saved.filter((v): v is number => Number.isInteger(v)) : []);
  } catch {
    return new Set();
  }
}

export function loadClosed(): Set<number> {
  try {
    return parseClosed(sessionStorage.getItem(CLOSED_KEY));
  } catch {
    return new Set();
  }
}

export function saveClosed(ids: ReadonlySet<number>): void {
  try {
    sessionStorage.setItem(CLOSED_KEY, JSON.stringify([...ids]));
  } catch {
    // Storage blocked: closed features just won't be remembered.
  }
}
