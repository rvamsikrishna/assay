import type { Finding, PrDetail, ReviewEvent, Severity, Verdict } from "../types";

export const SEVERITY_ORDER: readonly Severity[] = ["critical", "high", "medium", "low", "nit"];

/** The nine review headings (src/assay/review/categories.py). */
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

/** Dismissed, refuted, fixed by later commits or hidden by a rule: shown only in their own lists. */
export function isSetAside(finding: { state: string }): boolean {
  return ["dismissed", "rejected", "fixed", "suppressed", "folded"].includes(finding.state);
}

/** The finding to start on for a severity: one shown by default if any, in the order headings are shown. */
export function firstOfSeverity(detail: PrDetail, severity: Severity): Finding | undefined {
  const order = detail.headings.map((h) => h.slug);
  const candidates = detail.findings
    .filter((f) => !isSetAside(f) && f.severity === severity)
    .sort((a, b) => order.indexOf(a.category) - order.indexOf(b.category));
  return candidates.find((f) => f.confidence !== "speculative" && !f.below_strictness) ?? candidates[0];
}

/** Shown in the diff and counted: not set aside, and not below the repository's strictness. */
export function inView(finding: { state: string; below_strictness: boolean }): boolean {
  return !isSetAside(finding) && !finding.below_strictness;
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/**
 * The verifier's reason as the card shows it. When the app overruled a refutation (a protected
 * subject), the rule comes first, so the model's reasoning for "refuted" does not read as the
 * reason for the shown decision.
 */
export function verifierNote(verification: Finding["verification"]): string {
  const notes = verification.notes ?? "";
  if (!verification.kept) return notes;
  const said = `The verifier said ${verification.verifier_said ?? "refuted"}`;
  return `${verification.kept} ${notes ? `${said}: ${notes}` : `${said}.`}`;
}

/** The verification box's heading: the verifier's decision, or that screening set the finding
 * aside before any check (a problem already there before the PR, on lines it does not change). */
export function verifierHeading(verification: Finding["verification"]): string {
  if (verification.method === "screen") return "Set aside: there before this PR";
  return `Verifier ${verification.status}`;
}

export function capitalise(word: string): string {
  return word.charAt(0).toUpperCase() + word.slice(1);
}

/** The verdict's colour family in the stylesheet (.verdict-*, .tone-*). */
export function verdictTone(verdict: Verdict | null): "changes" | "careful" | "good" | "none" {
  if (verdict === null) return "none";
  return verdict === "needs_changes" ? "changes" : verdict === "careful_look" ? "careful" : "good";
}

export function riskLevel(score: number): "high" | "mid" | "low" {
  return score >= 60 ? "high" : score >= 30 ? "mid" : "low";
}

/** The three verdicts a review can carry on GitHub. */
export const REVIEW_EVENTS: { value: ReviewEvent; label: string; hint: string }[] = [
  { value: "COMMENT", label: "Comment", hint: "Feedback without a decision" },
  { value: "APPROVE", label: "Approve", hint: "Ready to merge" },
  { value: "REQUEST_CHANGES", label: "Request changes", hint: "Blocks merging until resolved" },
];

/** The verdict badge each one shows as; a comment carries none. */
export const EVENT_VERDICT = { COMMENT: null, APPROVE: "safe", REQUEST_CHANGES: "needs_changes" } as const;
