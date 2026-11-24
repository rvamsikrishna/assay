import { afterEach, describe, expect, it } from "vitest";

import {
  codeHref,
  findingHref,
  initialTab,
  isPrTab,
  parsePageParams,
  parseTabs,
  rememberTab,
  stepIndex,
  switcherHref,
} from "./workspace";

describe("page parameters", () => {
  it("reads what a link into a PR page asks for", () => {
    expect(parsePageParams("?tab=review")).toEqual({ tab: "review", severity: null, finding: null, focus: null });
    expect(parsePageParams("?severity=high").severity).toBe("high");
    expect(parsePageParams("?finding=42").finding).toBe(42);
    expect(parsePageParams("?path=api%2Forders.py&line=9&side=LEFT").focus).toEqual({
      path: "api/orders.py",
      side: "LEFT",
      line: 9,
    });
    expect(parsePageParams("?path=a.py").focus).toEqual({ path: "a.py", side: "RIGHT", line: null });
  });

  it("ignores what it does not know", () => {
    expect(parsePageParams("?tab=nope&severity=awful&finding=-3&line=x")).toEqual({
      tab: null,
      severity: null,
      finding: null,
      focus: null,
    });
    expect(parsePageParams("?finding=0").finding).toBeNull();
    expect(parsePageParams("").tab).toBeNull();
    expect(isPrTab("probe")).toBe(true);
    expect(isPrTab(3)).toBe(false);
  });

  it("opens the tab the link needs", () => {
    expect(initialTab(parsePageParams("?tab=chat&severity=high"))).toBe("chat");
    expect(initialTab(parsePageParams("?path=a.py"))).toBe("changes");
    expect(initialTab(parsePageParams("?finding=4"))).toBe("assessment");
    expect(initialTab(parsePageParams("?severity=low"))).toBe("assessment");
    expect(initialTab(parsePageParams(""))).toBe("overview");
  });

  it("builds links to a finding and to code", () => {
    expect(findingHref(3, 17)).toBe("/prs/3?finding=17");
    expect(codeHref(3, "src/a b.py", 12, "RIGHT")).toBe("/prs/3?path=src%2Fa+b.py&line=12&side=RIGHT");
    expect(parsePageParams(codeHref(3, "src/a b.py", 12, "LEFT").split("?")[1] ?? "").focus).toEqual({
      path: "src/a b.py",
      side: "LEFT",
      line: 12,
    });
  });
});

describe("remembered tabs", () => {
  afterEach(() => {
    sessionStorage.clear();
  });

  it("keeps only PR ids with tabs it knows", () => {
    expect(parseTabs('{"1":"changes","x":"review","2":"nope"}')).toEqual({ 1: "changes" });
    expect(parseTabs("[1]")).toEqual({});
    expect(parseTabs("not json")).toEqual({});
    expect(parseTabs(null)).toEqual({});
  });

  it("links the switcher to the tab each PR was left on", () => {
    expect(switcherHref(5, { 5: "diagram" })).toBe("/prs/5?tab=diagram");
    expect(switcherHref(5, { 5: "overview" })).toBe("/prs/5");
    expect(switcherHref(6, { 5: "diagram" })).toBe("/prs/6");
    rememberTab(7, "review");
    rememberTab(8, "chat");
    expect(switcherHref(7)).toBe("/prs/7?tab=review");
    expect(switcherHref(8)).toBe("/prs/8?tab=chat");
  });

  it("steps along the switcher and stops at either end", () => {
    expect(stepIndex(3, 0, 1)).toBe(1);
    expect(stepIndex(3, 2, 1)).toBe(2);
    expect(stepIndex(3, 0, -1)).toBe(0);
  });
});
