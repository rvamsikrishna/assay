import type { Severity } from "../types";

export const SEVERITY_ORDER: readonly Severity[] = ["critical", "high", "medium", "low", "nit"];

/** The nine review headings (src/prwb/review/categories.py). */
export const HEADINGS: readonly (readonly [string, string])[] = [
  ["security", "Security risks"],
  ["correctness", "Correctness"],
  ["design", "Design problems"],
  ["performance", "Inefficient changes"],
  ["breaking", "Breaking changes"],
  ["tests", "Tests"],
  ["error_handling", "Error handling and observability"],
  ["dependencies", "Dependencies and config"],
  ["maintainability", "Maintainability"],
];

export function percent(rate: number | null): string {
  return rate === null ? "—" : `${Math.round(rate * 100)}%`;
}

export function locationLabel(path: string | null, start: number | null, end: number | null): string {
  if (path === null) return "no file";
  if (start === null) return path;
  return start === end || end === null ? `${path}:${start}` : `${path}:${start}-${end}`;
}

/** Dismissed, refuted by verification, or fixed by later commits: shown only in their own lists. */
export function isSetAside(finding: { state: string }): boolean {
  return finding.state === "dismissed" || finding.state === "rejected" || finding.state === "fixed";
}

/** Shown in the diff and counted: not set aside, and not below the repository's strictness. */
export function inView(finding: { state: string; below_strictness: boolean }): boolean {
  return !isSetAside(finding) && !finding.below_strictness;
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}
