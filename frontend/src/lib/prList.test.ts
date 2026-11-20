import { describe, expect, it } from "vitest";

import { makeDetail } from "../test-fixtures";
import type { PrSummary } from "../types";
import { DEFAULT_FILTERS, DEFAULT_VIEW, matches, parseListView, visiblePrs } from "./prList";

function pr(overrides: Partial<PrSummary>): PrSummary {
  return { ...makeDetail().pr, ...overrides };
}

describe("matches", () => {
  it("by default shows open PRs still to review", () => {
    expect(matches(pr({ my_status: "analysed" }), DEFAULT_FILTERS)).toBe(true);
    expect(matches(pr({ my_status: "new" }), DEFAULT_FILTERS)).toBe(true);
    expect(matches(pr({ my_status: "posted" }), DEFAULT_FILTERS)).toBe(false);
    expect(matches(pr({ my_status: "approved" }), DEFAULT_FILTERS)).toBe(false);
    expect(matches(pr({ my_status: "ignored" }), DEFAULT_FILTERS)).toBe(false);
    expect(matches(pr({ state: "merged" }), DEFAULT_FILTERS)).toBe(false);
  });

  it("filters by status", () => {
    const done = { ...DEFAULT_FILTERS, status: "done" as const };
    expect(matches(pr({ my_status: "changes_requested" }), done)).toBe(true);
    expect(matches(pr({ my_status: "analysed" }), done)).toBe(false);
    expect(matches(pr({ my_status: "ignored" }), { ...DEFAULT_FILTERS, status: "ignored" })).toBe(true);
    expect(matches(pr({ my_status: "ignored", state: "closed" }), { ...DEFAULT_FILTERS, status: "all", openOnly: false })).toBe(
      true,
    );
  });

  it("filters by verdict, including not yet assessed", () => {
    expect(matches(pr({ verdict: "safe" }), { ...DEFAULT_FILTERS, verdict: "safe" })).toBe(true);
    expect(matches(pr({ verdict: "careful_look" }), { ...DEFAULT_FILTERS, verdict: "safe" })).toBe(false);
    expect(matches(pr({ verdict: null }), { ...DEFAULT_FILTERS, verdict: "none" })).toBe(true);
    expect(matches(pr({ verdict: "safe" }), { ...DEFAULT_FILTERS, verdict: "none" })).toBe(false);
  });

  it("matches text in title, repo, author or repo#number", () => {
    const item = pr({ title: "Fix login", repo: "acme/web", author: "bob", number: 42 });
    for (const text of ["login", "ACME/WEB", "bob", "web#42"]) {
      expect(matches(item, { ...DEFAULT_FILTERS, text })).toBe(true);
    }
    expect(matches(item, { ...DEFAULT_FILTERS, text: "nothing" })).toBe(false);
  });
});

describe("visiblePrs", () => {
  const items = [
    pr({ id: 1, repo: "b/b", number: 1, risk_score: 10, updated_at: "2026-01-02" }),
    pr({ id: 2, repo: "a/a", number: 2, risk_score: null, updated_at: "2026-01-05" }),
    pr({ id: 3, repo: "a/a", number: 1, risk_score: 70, updated_at: "2026-01-01" }),
    pr({ id: 4, repo: "c/c", number: 1, risk_score: 10, updated_at: "2026-01-04" }),
  ];

  it("orders by risk, unscored last, ties by most recent", () => {
    expect(visiblePrs(items, DEFAULT_FILTERS, "risk").map((p) => p.id)).toEqual([3, 4, 1, 2]);
  });

  it("orders by repo and number, or by most recent", () => {
    expect(visiblePrs(items, DEFAULT_FILTERS, "repo").map((p) => p.id)).toEqual([3, 2, 1, 4]);
    expect(visiblePrs(items, DEFAULT_FILTERS, "updated").map((p) => p.id)).toEqual([2, 4, 1, 3]);
  });

  it("does not modify its input", () => {
    const copy = [...items];
    visiblePrs(items, DEFAULT_FILTERS, "risk");
    expect(items).toEqual(copy);
  });
});

describe("parseListView", () => {
  it("reads back a saved view", () => {
    const view = { filters: { text: "shop", verdict: "safe", status: "all", openOnly: false }, sort: "repo" };
    expect(parseListView(JSON.stringify(view))).toEqual(view);
  });

  it("falls back to the default when nothing usable is saved", () => {
    expect(parseListView(null)).toEqual(DEFAULT_VIEW);
    expect(parseListView("not json")).toEqual(DEFAULT_VIEW);
    expect(parseListView("42")).toEqual(DEFAULT_VIEW);
  });

  it("replaces unknown or missing fields one by one", () => {
    const saved = JSON.stringify({ filters: { status: "done", verdict: "maybe", openOnly: "yes" }, sort: "size" });
    expect(parseListView(saved)).toEqual({ filters: { ...DEFAULT_FILTERS, status: "done" }, sort: "risk" });
  });
});
