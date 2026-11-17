// Turning parsed hunks into rows for the unified and split views, and finding the hidden
// gaps between hunks that context expansion can reveal.

import type { DiffFileData, DiffHunk, LineKind, Side } from "../types";

export interface LineRow {
  kind: LineKind;
  text: string;
  oldNo: number | null;
  newNo: number | null;
  noNewline: boolean;
  /** Lines from context expansion are outside the diff; GitHub rejects comments on them. */
  expanded: boolean;
}

export interface SplitRow {
  left: LineRow | null;
  right: LineRow | null;
}

/** Hidden unchanged lines before hunk `index` (index === hunks.length means after the last). */
export interface Gap {
  index: number;
  newStart: number;
  /** null when the end is unknown (after the last hunk, before the file is loaded). */
  newEnd: number | null;
  /** old line number = new line number + offset, inside this gap */
  offset: number;
}

function nextLine(start: number, count: number): number {
  // In a unified diff a zero-length range names the line before it.
  return count === 0 ? start + 1 : start + count;
}

export function hunkRows(hunk: DiffHunk): LineRow[] {
  return hunk.lines.map(([kind, text, oldNo, newNo, noNewline]) => ({
    kind,
    text,
    oldNo,
    newNo,
    noNewline,
    expanded: false,
  }));
}

export function gaps(file: DiffFileData, totalNewLines: number | null): Gap[] {
  const result: Gap[] = [];
  let nextNew = 1;
  let offset = 0;
  file.hunks.forEach((hunk, index) => {
    const firstNew = hunk.new_lines === 0 ? hunk.new_start + 1 : hunk.new_start;
    if (firstNew > nextNew) {
      result.push({ index, newStart: nextNew, newEnd: firstNew - 1, offset });
    }
    nextNew = nextLine(hunk.new_start, hunk.new_lines);
    offset = nextLine(hunk.old_start, hunk.old_lines) - nextNew;
  });
  if (file.hunks.length > 0 && (totalNewLines === null || totalNewLines >= nextNew)) {
    result.push({ index: file.hunks.length, newStart: nextNew, newEnd: totalNewLines, offset });
  }
  return result;
}

export function gapSize(gap: Gap): number | null {
  return gap.newEnd === null ? null : gap.newEnd - gap.newStart + 1;
}

export function expandGap(gap: Gap, newFileLines: readonly string[]): LineRow[] {
  const end = Math.min(gap.newEnd ?? newFileLines.length, newFileLines.length);
  const rows: LineRow[] = [];
  for (let n = gap.newStart; n <= end; n++) {
    rows.push({
      kind: "context",
      text: newFileLines[n - 1] ?? "",
      oldNo: n + gap.offset,
      newNo: n,
      noNewline: false,
      expanded: true,
    });
  }
  return rows;
}

/** Pair removed and added lines side by side; context lines appear on both sides. */
export function toSplit(rows: readonly LineRow[]): SplitRow[] {
  const out: SplitRow[] = [];
  let removed: LineRow[] = [];
  let added: LineRow[] = [];
  const flush = (): void => {
    const length = Math.max(removed.length, added.length);
    for (let i = 0; i < length; i++) out.push({ left: removed[i] ?? null, right: added[i] ?? null });
    removed = [];
    added = [];
  };
  for (const row of rows) {
    if (row.kind === "del") {
      if (added.length > 0) flush();
      removed.push(row);
    } else if (row.kind === "add") {
      added.push(row);
    } else {
      flush();
      out.push({ left: row, right: row });
    }
  }
  flush();
  return out;
}

export function rowNumber(row: LineRow, side: Side): number | null {
  return side === "LEFT" ? row.oldNo : row.newNo;
}

/** The side a row is commented on: removed lines on the left, everything else on the right. */
export function rowSide(row: LineRow): Side {
  return row.kind === "del" ? "LEFT" : "RIGHT";
}

export function filePath(file: DiffFileData): string {
  return file.new_path ?? file.old_path ?? "";
}

/** True when start..end on `side` are all visible in one hunk (GitHub's rule for comments). */
export function inOneHunk(file: DiffFileData, side: Side, start: number, end: number): boolean {
  if (start > end) return false;
  return file.hunks.some((hunk) => {
    const numbers = new Set<number>();
    for (const [, , oldNo, newNo] of hunk.lines) {
      const n = side === "LEFT" ? oldNo : newNo;
      if (n !== null) numbers.add(n);
    }
    for (let n = start; n <= end; n++) if (!numbers.has(n)) return false;
    return true;
  });
}
