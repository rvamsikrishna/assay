import { describe, expect, it } from "vitest";

import { lineDiff } from "./lineDiff";

describe("lineDiff", () => {
  it("marks kept, removed and added lines in order", () => {
    expect(lineDiff("a\nb\nc", "a\nx\nc\nd")).toEqual([
      { kind: "same", text: "a" },
      { kind: "removed", text: "b" },
      { kind: "added", text: "x" },
      { kind: "same", text: "c" },
      { kind: "added", text: "d" },
    ]);
  });

  it("handles identical and empty texts", () => {
    expect(lineDiff("same", "same")).toEqual([{ kind: "same", text: "same" }]);
    expect(lineDiff("", "new")).toEqual([
      { kind: "removed", text: "" },
      { kind: "added", text: "new" },
    ]);
  });

  it("gives up line matching on very large texts", () => {
    const big = Array.from({ length: 2100 }, (_, n) => String(n)).join("\n");
    const result = lineDiff(big, big);
    expect(result.filter((l) => l.kind === "removed")).toHaveLength(2100);
  });
});
