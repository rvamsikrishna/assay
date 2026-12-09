import { describe, expect, it } from "vitest";

import { makeDetail, makeFinding } from "../test-fixtures";
import { codeSpans, pageTitle, shownByDefault, suggestedEvent } from "./format";

describe("shownByDefault", () => {
  it("counts what the Assessment lists without a click", () => {
    expect(shownByDefault(makeFinding({ confidence: "likely" }))).toBe(true);
    expect(shownByDefault(makeFinding({ confidence: "speculative" }))).toBe(false);
    expect(shownByDefault(makeFinding({ state: "dismissed" }))).toBe(false);
    expect(shownByDefault(makeFinding({ state: "folded" }))).toBe(false);
    expect(shownByDefault(makeFinding({ below_strictness: true }))).toBe(false);
  });
});

describe("pageTitle", () => {
  it("puts the run's state in front while it is not finished", () => {
    expect(pageTitle("acme/shop#1 Sort", "running")).toBe("Running · acme/shop#1 Sort · Assay");
    expect(pageTitle("acme/shop#1 Sort", "queued")).toBe("Queued · acme/shop#1 Sort · Assay");
    expect(pageTitle("acme/shop#1 Sort", "waiting")).toBe("Waiting · acme/shop#1 Sort · Assay");
    expect(pageTitle("acme/shop#1 Sort", "paused")).toBe("Paused · acme/shop#1 Sort · Assay");
    expect(pageTitle("acme/shop#1 Sort", "done")).toBe("acme/shop#1 Sort · Assay");
    expect(pageTitle("acme/shop#1 Sort", null)).toBe("acme/shop#1 Sort · Assay");
  });
});

describe("suggestedEvent", () => {
  it("follows Assay's verdict when the follow-up suggests nothing", () => {
    const base = makeDetail();
    const run = base.done_run;
    if (run === null) throw new Error("fixture has no run");
    const withVerdict = (verdict: "needs_changes" | "careful_look" | "safe") =>
      makeDetail({ done_run: { ...run, verdict }, follow_up: { ...base.follow_up, readiness: null } });
    expect(suggestedEvent(withVerdict("needs_changes"))).toEqual({
      event: "REQUEST_CHANGES",
      why: "Assay's verdict, Needs changes,",
    });
    expect(suggestedEvent(withVerdict("careful_look"))?.event).toBe("COMMENT");
    expect(suggestedEvent(withVerdict("safe"))?.event).toBe("APPROVE");
  });

  it("prefers the follow-up's suggestion, and says nothing without a verdict", () => {
    const base = makeDetail();
    const followed = makeDetail({ follow_up: { ...base.follow_up, readiness: { event: "APPROVE", reasons: [] } } });
    expect(suggestedEvent(followed)).toEqual({ event: "APPROVE", why: "The follow-up" });
    const bare = makeDetail({ done_run: null, follow_up: { ...base.follow_up, readiness: null } });
    expect(suggestedEvent(bare)).toBeNull();
  });
});

describe("codeSpans", () => {
  it("splits code spans out of model prose", () => {
    expect(codeSpans("Read `tokens.py` and `views.py` first.")).toEqual([
      { code: false, text: "Read " },
      { code: true, text: "tokens.py" },
      { code: false, text: " and " },
      { code: true, text: "views.py" },
      { code: false, text: " first." },
    ]);
  });

  it("keeps a lone backtick and plain text as they are", () => {
    expect(codeSpans("no code here")).toEqual([{ code: false, text: "no code here" }]);
    expect(codeSpans("a ` b")).toEqual([{ code: false, text: "a ` b" }]);
    expect(codeSpans("``")).toEqual([{ code: false, text: "``" }]);
    expect(codeSpans("")).toEqual([]);
  });
});
