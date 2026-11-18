// Code references in chat answers. The model is asked to cite as `path:line` or
// `path:start-end`, with " (base)" for the version before the change.

import type { Side } from "../types";

export interface Citation {
  /** Another repository, when the citation names one (owner/name:path:line). */
  repo: string | null;
  path: string;
  start: number;
  end: number;
  side: Side;
}

const CITATION = /^(?:([\w.-]+\/[\w.-]+):)?([^\s`:]+):(\d+)(?:-(\d+))?( \(base\))?$/;

export function parseCitation(text: string): Citation | null {
  const match = CITATION.exec(text.trim());
  if (!match?.[2] || !match[3]) return null;
  const start = Number(match[3]);
  const end = match[4] ? Number(match[4]) : start;
  if (start < 1 || end < start) return null;
  return { repo: match[1]?.toLowerCase() ?? null, path: match[2], start, end, side: match[5] ? "LEFT" : "RIGHT" };
}
