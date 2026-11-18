// Code references in chat answers. The model is asked to cite as `path:line` or
// `path:start-end`, with " (base)" for the version before the change.

import type { Side } from "../types";

export interface Citation {
  path: string;
  start: number;
  end: number;
  side: Side;
}

const CITATION = /^([^\s`:]+):(\d+)(?:-(\d+))?( \(base\))?$/;

export function parseCitation(text: string): Citation | null {
  const match = CITATION.exec(text.trim());
  if (!match?.[1] || !match[2]) return null;
  const start = Number(match[2]);
  const end = match[3] ? Number(match[3]) : start;
  if (start < 1 || end < start) return null;
  return { path: match[1], start, end, side: match[4] ? "LEFT" : "RIGHT" };
}
