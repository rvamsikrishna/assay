import { describe, expect, it } from "vitest";

import { makeDetail } from "../test-fixtures";
import type { FeatureBrief, PrSummary } from "../types";
import { featureStatus, featureTotals, groupRows, parseClosed } from "./features";

const FEATURE: FeatureBrief = {
  id: 7,
  label: "PAY-7",
  kind: "feature",
  member_count: 2,
  note: "",
};

function pr(id: number, overrides: Partial<PrSummary> = {}): PrSummary {
  return { ...makeDetail().pr, id, ...overrides };
}

describe("groupRows", () => {
  const list = [pr(1), pr(2, { feature: FEATURE }), pr(3), pr(4, { feature: FEATURE })];

  it("puts a closed feature's PRs under one row where its first PR is", () => {
    const rows = groupRows(list, new Set([7]));
    expect(rows.map((r) => (r.kind === "pr" ? `pr${r.pr.id}` : `feature${r.feature.id}:${r.prs.length}`))).toEqual([
      "pr1",
      "feature7:2",
      "pr3",
    ]);
  });

  it("lists an open feature's PRs after its row", () => {
    const rows = groupRows(list, new Set());
    expect(rows.map((r) => (r.kind === "pr" ? `${r.inFeature ? "in" : "pr"}${r.pr.id}` : "feature"))).toEqual([
      "pr1",
      "feature",
      "in2",
      "in4",
      "pr3",
    ]);
    expect(rows[1]).toMatchObject({ kind: "feature", expanded: true });
  });
});

describe("featureTotals", () => {
  it("takes the worst verdict, the highest risk and the sums", () => {
    const run = makeDetail().done_run;
    if (!run) throw new Error("the fixture has a run");
    const totals = featureTotals([
      pr(1, {
        verdict: "safe",
        risk_score: 10,
        severity_counts: { high: 1 },
        additions: 3,
        deletions: 1,
      }),
      pr(2, {
        verdict: "needs_changes",
        risk_score: 70,
        severity_counts: { high: 2, low: 1 },
        additions: 4,
        deletions: 0,
      }),
      pr(3, {
        verdict: null,
        risk_score: null,
        severity_counts: {},
        additions: 0,
        deletions: 0,
        run: { ...run, status: "running" },
      }),
    ]);
    expect(totals).toEqual({
      risk: 70,
      verdict: "needs_changes",
      severity: { high: 3, low: 1 },
      additions: 7,
      deletions: 1,
      analysed: 2,
      running: 1,
      needsChanges: 1,
    });
    expect(featureStatus(totals, 3)).toBe("2 of 3 analysed · 1 running · 1 needs changes");
  });

  it("has nothing to show before any analysis", () => {
    const totals = featureTotals([pr(1, { verdict: null, risk_score: null })]);
    expect([totals.verdict, totals.risk]).toEqual([null, null]);
    expect(featureStatus({ ...totals, needsChanges: 2 }, 1)).toBe("0 of 1 analysed · 2 need changes");
  });
});

describe("parseClosed", () => {
  it("keeps whole numbers and ignores anything else", () => {
    expect([...parseClosed('[1, 2.5, "x", 3]')]).toEqual([1, 3]);
    expect(parseClosed("{")).toEqual(new Set());
    expect(parseClosed("{}")).toEqual(new Set());
    expect(parseClosed(null)).toEqual(new Set());
  });
});
