import { describe, expect, it } from "vitest";

import { defaultLabel, levelLabel, onOff, ownChoice, USE_DEFAULT } from "./reviewDefaults";

describe("ownChoice", () => {
  it("shows the repository's own value, or the default when it has none", () => {
    expect(ownChoice("high")).toBe("high");
    expect(ownChoice(false)).toBe(false);
    expect(ownChoice(null)).toBe(USE_DEFAULT);
  });
});

describe("labels", () => {
  it("names what the default is now", () => {
    expect(defaultLabel("Medium")).toBe("Use default (Medium)");
    expect(defaultLabel(onOff(true))).toBe("Use default (on)");
  });

  it("finds a level's label, or falls back to its name", () => {
    const levels = [{ name: "auto", label: "Auto" }];
    expect(levelLabel(levels, "auto")).toBe("Auto");
    expect(levelLabel(levels, "high")).toBe("high");
  });
});
