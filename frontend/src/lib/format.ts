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

/**
 * Listed by default on the Assessment, and so counted on its tab: in view and not speculative.
 * Speculative findings stay one click away there, so a count must not include them.
 */
export function shownByDefault(finding: { state: string; below_strictness: boolean; confidence: string }): boolean {
  return inView(finding) && finding.confidence !== "speculative";
}

/** The browser tab's title: the PR, with the run's state in front while it is not finished. */
export function pageTitle(title: string, runStatus: string | null | undefined): string {
  const state =
    runStatus === "queued"
      ? "Queued · "
      : runStatus === "running"
        ? "Running · "
        : runStatus === "waiting"
          ? "Waiting · "
          : runStatus === "paused"
            ? "Paused · "
            : "";
  return `${state}${title} · Assay`;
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

const FROM_VERDICT: Record<Verdict, { event: ReviewEvent; label: string }> = {
  needs_changes: { event: "REQUEST_CHANGES", label: "Needs changes" },
  careful_look: { event: "COMMENT", label: "Needs a careful look" },
  safe: { event: "APPROVE", label: "Safe to approve" },
};

/** The GitHub verdict to suggest: the follow-up's when it has one, else from Assay's verdict. */
export function suggestedEvent(detail: PrDetail): { event: ReviewEvent; why: string } | null {
  const readiness = detail.follow_up.readiness;
  if (readiness?.event) return { event: readiness.event, why: "The follow-up" };
  const verdict = detail.done_run?.verdict;
  if (!verdict) return null;
  const { event, label } = FROM_VERDICT[verdict];
  return { event, why: `Assay's verdict, ${label},` };
}

/**
 * Model prose split into plain text and `code` spans, so a short line can show code without
 * a Markdown block around it. A backtick with no partner stays as typed; nothing else is read.
 */
export function codeSpans(text: string): { code: boolean; text: string }[] {
  const parts: { code: boolean; text: string }[] = [];
  const pattern = /`([^`\n]+)`/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) parts.push({ code: false, text: text.slice(last, match.index) });
    parts.push({ code: true, text: match[1] ?? "" });
    last = match.index + match[0].length;
  }
  if (last < text.length) parts.push({ code: false, text: text.slice(last) });
  return parts;
}
