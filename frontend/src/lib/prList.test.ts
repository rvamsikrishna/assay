import { describe, expect, it } from "vitest";

import { makeDetail } from "../test-fixtures";
import type { PrSummary } from "../types";
import {
  DEFAULT_FILTERS,
  DEFAULT_VIEW,
  dueLabel,
  dueState,
  localToday,
  matches,
  ownerCounts,
  parseListView,
  repoOwner,
  stateCounts,
  visiblePrs,
} from "./prList";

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
    expect(matches(pr({ my_status: "ignored", state: "closed" }), { ...DEFAULT_FILTERS, status: "all", state: "all" })).toBe(
      true,
    );
  });

  it("filters by the PR's state, drafts counting as open", () => {
    const open = pr({ state: "open", draft: false });
    const draft = pr({ state: "open", draft: true });
    const merged = pr({ state: "merged" });
    const closed = pr({ state: "closed" });
    const shown = (state: "open" | "draft" | "merged" | "closed" | "all") =>
      [open, draft, merged, closed].map((item) => matches(item, { ...DEFAULT_FILTERS, state }));
    expect(shown("open")).toEqual([true, true, false, false]);
    expect(shown("draft")).toEqual([false, true, false, false]);
    expect(shown("merged")).toEqual([false, false, true, false]);
    expect(shown("closed")).toEqual([false, false, false, true]);
    expect(shown("all")).toEqual([true, true, true, true]);
  });

  it("filters by verdict, including not yet assessed", () => {
    expect(matches(pr({ verdict: "safe" }), { ...DEFAULT_FILTERS, verdict: "safe" })).toBe(true);
    expect(matches(pr({ verdict: "careful_look" }), { ...DEFAULT_FILTERS, verdict: "safe" })).toBe(false);
    expect(matches(pr({ verdict: null }), { ...DEFAULT_FILTERS, verdict: "none" })).toBe(true);
    expect(matches(pr({ verdict: "safe" }), { ...DEFAULT_FILTERS, verdict: "none" })).toBe(false);
  });

  it("filters by one of your tags", () => {
    const backend = { ...DEFAULT_FILTERS, tag: "backend" };
    expect(matches(pr({ tags: ["frontend", "backend"] }), backend)).toBe(true);
    expect(matches(pr({ tags: ["frontend"] }), backend)).toBe(false);
    expect(matches(pr({ tags: [] }), DEFAULT_FILTERS)).toBe(true);
  });

  it("filters by the repository's owner, not a name that merely contains it", () => {
    const acme = { ...DEFAULT_FILTERS, owner: "acme" };
    expect(matches(pr({ repo: "acme/web" }), acme)).toBe(true);
    expect(matches(pr({ repo: "acme-labs/web" }), acme)).toBe(false);
    expect(matches(pr({ repo: "bob/acme" }), acme)).toBe(false);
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

  it("orders by priority, then the earliest due date, then risk", () => {
    const ranked = [
      pr({ id: 1, priority: "low", risk_score: 90 }),
      pr({ id: 2, priority: "normal", risk_score: 10, due_on: "2026-11-25" }),
      pr({ id: 3, priority: "urgent", risk_score: 5 }),
      pr({ id: 4, priority: "normal", risk_score: 80 }),
      pr({ id: 5, priority: "normal", risk_score: 20, due_on: "2026-11-21" }),
      pr({ id: 6, priority: "high", risk_score: 40 }),
    ];
    expect(visiblePrs(ranked, DEFAULT_FILTERS, "priority").map((p) => p.id)).toEqual([3, 6, 5, 2, 4, 1]);
  });

  it("does not modify its input", () => {
    const copy = [...items];
    visiblePrs(items, DEFAULT_FILTERS, "risk");
    expect(items).toEqual(copy);
  });
});

describe("repoOwner", () => {
  it("takes the part before the slash", () => {
    expect(repoOwner("acme/web")).toBe("acme");
    expect(repoOwner("solo")).toBe("solo");
  });
});

describe("ownerCounts", () => {
  const items = [
    pr({ repo: "zed/app" }),
    pr({ repo: "acme/web" }),
    pr({ repo: "acme/api", verdict: "safe" }),
    pr({ repo: "acme/web", state: "merged" }),
    pr({ repo: "bob/tools", state: "closed" }),
  ];

  it("lists every owner alphabetically with the PRs the other filters let through", () => {
    expect(ownerCounts(items, DEFAULT_FILTERS)).toEqual([
      { owner: "acme", count: 2 },
      { owner: "bob", count: 0 },
      { owner: "zed", count: 1 },
    ]);
  });

  it("ignores its own filter, so the other owners keep their counts", () => {
    const filters = { ...DEFAULT_FILTERS, owner: "zed", verdict: "safe" as const };
    expect(ownerCounts(items, filters).map((o) => o.count)).toEqual([1, 0, 0]);
  });
});

describe("stateCounts", () => {
  const items = [
    pr({ state: "open" }),
    pr({ state: "open", draft: true }),
    pr({ state: "merged" }),
    pr({ state: "merged", my_status: "approved" }),
    pr({ state: "closed", repo: "bob/tools" }),
  ];

  it("counts what each state would show under the other filters", () => {
    expect(stateCounts(items, DEFAULT_FILTERS)).toEqual({ open: 2, draft: 1, merged: 1, closed: 1, all: 4 });
    expect(stateCounts(items, { ...DEFAULT_FILTERS, owner: "bob" })).toEqual({
      open: 0,
      draft: 0,
      merged: 0,
      closed: 1,
      all: 1,
    });
  });

  it("ignores its own filter", () => {
    expect(stateCounts(items, { ...DEFAULT_FILTERS, state: "closed" })).toEqual(stateCounts(items, DEFAULT_FILTERS));
  });
});

describe("parseListView", () => {
  it("reads back a saved view", () => {
    const view = {
      filters: { text: "shop", verdict: "safe", status: "all", state: "merged", tag: "backend", owner: "acme" },
      sort: "repo",
    };
    expect(parseListView(JSON.stringify(view))).toEqual(view);
  });

  it("falls back to the default when nothing usable is saved", () => {
    expect(parseListView(null)).toEqual(DEFAULT_VIEW);
    expect(parseListView("not json")).toEqual(DEFAULT_VIEW);
    expect(parseListView("42")).toEqual(DEFAULT_VIEW);
  });

  it("reads the Open only checkbox of a view saved before the state filter", () => {
    const view = (openOnly: boolean) => parseListView(JSON.stringify({ filters: { openOnly } })).filters.state;
    expect(view(true)).toBe("open");
    expect(view(false)).toBe("all");
  });

  it("replaces unknown or missing fields one by one", () => {
    const saved = JSON.stringify({ filters: { status: "done", verdict: "maybe", state: "gone" }, sort: "size" });
    expect(parseListView(saved)).toEqual({ filters: { ...DEFAULT_FILTERS, status: "done" }, sort: "risk" });
  });
});

describe("dueState", () => {
  it("compares a due date with today", () => {
    expect(dueState(null, "2026-11-20")).toBeNull();
    expect(dueState("2026-11-19", "2026-11-20")).toBe("overdue");
    expect(dueState("2026-11-20", "2026-11-20")).toBe("today");
    expect(dueState("2026-11-22", "2026-11-20")).toBe("upcoming");
  });

  it("says when it is due in words", () => {
    expect(dueLabel("2026-11-22", "2026-11-20")).toBe("by Sun 22 Nov");
    expect(dueLabel("2026-11-20", "2026-11-20")).toBe("due today");
    expect(dueLabel("2026-11-18", "2026-11-20")).toBe("overdue since Wed 18 Nov");
    expect(dueLabel("2027-01-04", "2026-11-20")).toBe("by Mon 4 Jan 2027");
  });

  it("formats today in local time", () => {
    expect(localToday(new Date(2026, 0, 5, 23, 30))).toBe("2026-01-05");
  });
});
