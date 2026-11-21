// Words for the cost estimate shown before a large analysis.

/** For a large PR reviewed in groups, a sentence with a leading space; empty otherwise. */
export function groupsNote(estimate: { groups?: number; grouping?: boolean }): string {
  const groups = estimate.groups ?? 1;
  if (groups <= 1) return "";
  const grouping = estimate.grouping ? ", grouped with one small model call" : "";
  return ` Too large for one review: reviewed in ${String(groups)} groups${grouping}, so each agent runs ${String(groups)} times.`;
}

/** The review effort's extra calls in the estimate, as a sentence with a leading space; empty when none. */
export function effortExtras(estimate: { plan?: boolean; second_rounds?: number }): string {
  const rounds = estimate.second_rounds ?? 0;
  const parts: string[] = [];
  if (estimate.plan) parts.push("a review plan");
  if (rounds > 0) parts.push(`a second round for ${String(rounds)} agent${rounds === 1 ? "" : "s"}`);
  return parts.length > 0 ? ` Includes ${parts.join(" and ")} (review effort).` : "";
}
