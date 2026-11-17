import { describe, expect, it } from "vitest";

import type { DiffFileData, DiffHunk, DiffLineTuple } from "../types";
import { expandGap, filePath, gaps, gapSize, hunkRows, inOneHunk, rowSide, toSplit } from "./diff";

function hunk(oldStart: number, oldLines: number, newStart: number, newLines: number, lines: DiffLineTuple[]): DiffHunk {
  return { old_start: oldStart, old_lines: oldLines, new_start: newStart, new_lines: newLines, section: "", lines };
}

function at<T>(items: readonly T[], index: number): T {
  const item = items.at(index);
  if (item === undefined) throw new Error(`no item at ${index}`);
  return item;
}

function file(hunks: DiffHunk[]): DiffFileData {
  return {
    old_path: "a.py",
    new_path: "a.py",
    status: "modified",
    binary: false,
    similarity: null,
    old_mode: null,
    new_mode: null,
    additions: 0,
    deletions: 0,
    hunks,
  };
}

// Lines 10-12 old become 10-13 new: one line replaced by two.
const first = hunk(10, 3, 10, 4, [
  ["context", "a", 10, 10, false],
  ["del", "b", 11, null, false],
  ["add", "B1", null, 11, false],
  ["add", "B2", null, 12, false],
  ["context", "c", 12, 13, false],
]);
// Later, one line deleted: old 30-31 -> new 31.
const second = hunk(30, 2, 31, 1, [
  ["del", "x", 30, null, false],
  ["context", "y", 31, 31, false],
]);

describe("gaps", () => {
  it("finds hidden lines before, between and after hunks", () => {
    expect(gaps(file([first, second]), 40)).toEqual([
      { index: 0, newStart: 1, newEnd: 9, offset: 0 },
      { index: 1, newStart: 14, newEnd: 30, offset: -1 },
      { index: 2, newStart: 32, newEnd: 40, offset: 0 },
    ]);
  });

  it("leaves the tail open until the file length is known", () => {
    const result = gaps(file([first]), null);
    expect(result.at(-1)).toEqual({ index: 1, newStart: 14, newEnd: null, offset: -1 });
    expect(gapSize(at(result, -1))).toBeNull();
  });

  it("has no tail when the last hunk reaches the end", () => {
    expect(gaps(file([first]), 13).map((g) => g.index)).toEqual([0]);
  });

  it("handles a pure insertion at the top (zero-length old range)", () => {
    const insert = hunk(0, 0, 1, 2, [
      ["add", "new1", null, 1, false],
      ["add", "new2", null, 2, false],
    ]);
    expect(gaps(file([insert]), 5)).toEqual([{ index: 1, newStart: 3, newEnd: 5, offset: -2 }]);
  });

  it("handles a pure deletion (zero-length new range)", () => {
    const remove = hunk(5, 2, 4, 0, [
      ["del", "gone1", 5, null, false],
      ["del", "gone2", 6, null, false],
    ]);
    expect(gaps(file([remove]), 8)).toEqual([
      { index: 0, newStart: 1, newEnd: 4, offset: 0 },
      { index: 1, newStart: 5, newEnd: 8, offset: 2 },
    ]);
  });
});

describe("expandGap", () => {
  it("maps new line numbers back to old ones with the gap offset", () => {
    const lines = Array.from({ length: 40 }, (_, i) => `line ${i + 1}`);
    const rows = expandGap({ index: 1, newStart: 14, newEnd: 16, offset: -1 }, lines);
    expect(rows.map((r) => [r.newNo, r.oldNo, r.text, r.expanded])).toEqual([
      [14, 13, "line 14", true],
      [15, 14, "line 15", true],
      [16, 15, "line 16", true],
    ]);
  });

  it("stops at the end of the file", () => {
    expect(expandGap({ index: 1, newStart: 3, newEnd: null, offset: 0 }, ["a", "b", "c", "d"])).toHaveLength(2);
  });
});

describe("toSplit", () => {
  it("pairs removals with additions and repeats context on both sides", () => {
    const pairs = toSplit(hunkRows(first));
    expect(pairs.map((p) => [p.left?.text ?? null, p.right?.text ?? null])).toEqual([
      ["a", "a"],
      ["b", "B1"],
      [null, "B2"],
      ["c", "c"],
    ]);
  });

  it("does not pair an addition with a later removal", () => {
    const rows = hunkRows(
      hunk(1, 1, 1, 1, [
        ["add", "new", null, 1, false],
        ["del", "old", 1, null, false],
      ]),
    );
    expect(toSplit(rows).map((p) => [p.left?.text ?? null, p.right?.text ?? null])).toEqual([
      [null, "new"],
      ["old", null],
    ]);
  });
});

describe("helpers", () => {
  it("knows which side a row is commented on", () => {
    const rows = hunkRows(first);
    expect([rowSide(at(rows, 0)), rowSide(at(rows, 1)), rowSide(at(rows, 2))]).toEqual(["RIGHT", "LEFT", "RIGHT"]);
  });

  it("checks that a range sits inside one hunk", () => {
    const f = file([first, second]);
    expect(inOneHunk(f, "RIGHT", 10, 13)).toBe(true);
    expect(inOneHunk(f, "LEFT", 11, 11)).toBe(true);
    expect(inOneHunk(f, "RIGHT", 13, 31)).toBe(false);
    expect(inOneHunk(f, "RIGHT", 20, 20)).toBe(false);
    expect(inOneHunk(f, "RIGHT", 12, 11)).toBe(false);
  });

  it("names a file by its new path, or old path when deleted", () => {
    expect(filePath({ ...file([]), new_path: null, old_path: "gone.py" })).toBe("gone.py");
  });
});
