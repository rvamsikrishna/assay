// Words for the cost estimate shown before a large analysis.

/** The review effort's extra calls in the estimate, as a sentence with a leading space; empty when none. */
export function effortExtras(estimate: { plan?: boolean; second_rounds?: number }): string {
  const rounds = estimate.second_rounds ?? 0;
  const parts: string[] = [];
  if (estimate.plan) parts.push("a review plan");
  if (rounds > 0) parts.push(`a second round for ${String(rounds)} agent${rounds === 1 ? "" : "s"}`);
  return parts.length > 0 ? ` Includes ${parts.join(" and ")} (review effort).` : "";
}
