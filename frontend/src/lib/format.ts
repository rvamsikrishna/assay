import type { Severity } from "../types";

export const SEVERITY_ORDER: readonly Severity[] = ["critical", "high", "medium", "low", "nit"];

export function locationLabel(path: string | null, start: number | null, end: number | null): string {
  if (path === null) return "no file";
  if (start === null) return path;
  return start === end || end === null ? `${path}:${start}` : `${path}:${start}-${end}`;
}

/** Dismissed by the user or refuted by verification: shown only in their own lists. */
export function isSetAside(finding: { state: string }): boolean {
  return finding.state === "dismissed" || finding.state === "rejected";
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}
