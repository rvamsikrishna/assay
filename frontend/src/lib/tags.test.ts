import { describe, expect, it } from "vitest";

import { allTags, normaliseTag, tagHue } from "./tags";

describe("tags", () => {
  it("normalises like the server", () => {
    expect(normaliseTag("  Back\tMerge ")).toBe("back merge");
    expect(normaliseTag("   ")).toBe("");
  });

  it("gives a tag the same hue every time, and different tags different hues", () => {
    expect(tagHue("frontend")).toBe(tagHue("frontend"));
    expect(tagHue("frontend")).toBeGreaterThanOrEqual(0);
    expect(tagHue("frontend")).toBeLessThan(360);
    expect(new Set(["frontend", "backend", "back merge", "hotfix"].map(tagHue)).size).toBe(4);
  });

  it("lists every tag once, alphabetically", () => {
    expect(allTags([["hotfix", "frontend"], ["frontend"], []])).toEqual(["frontend", "hotfix"]);
  });
});
