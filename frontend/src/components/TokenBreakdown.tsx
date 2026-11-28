import { Fragment } from "react";

import { cachedShare, compactTokens } from "../lib/tokens";
import type { TokenUsage } from "../types";

const KINDS = [
  ["input", "New input"],
  ["cache_read", "Cache read"],
  ["cache_write", "Cache write"],
  ["output", "Output"],
] as const;

/**
 * The tokens of the finished analysis beside its cost in the PR header. The total is the
 * summary; opening it shows each kind and each model.
 */
export function TokenBreakdown({ usage }: { usage: TokenUsage }) {
  if (usage.total === 0) return null;
  const cached = cachedShare(usage);
  return (
    <details className="token-usage">
      <summary className="mono xs muted" title={`${usage.total.toLocaleString("en-GB")} tokens`}>
        {compactTokens(usage.total)} tokens
      </summary>
      <div className="token-usage-panel" role="group" aria-label="Token breakdown">
        <dl className="stats">
          {KINDS.map(([key, label]) => (
            <Fragment key={key}>
              <dt>{label}</dt>
              <dd className="mono">{compactTokens(usage[key])}</dd>
            </Fragment>
          ))}
          <dt className="token-total">Total</dt>
          <dd className="mono token-total">{compactTokens(usage.total)}</dd>
        </dl>
        {cached !== null && cached > 0 && <p className="xs sub">{cached}% read from the cache.</p>}
        {usage.by_model.length > 1 && (
          <dl className="stats token-models">
            {usage.by_model.map((m) => (
              <Fragment key={m.model}>
                <dt className="mono xs">{m.model}</dt>
                <dd className="mono">{compactTokens(m.total)}</dd>
              </Fragment>
            ))}
          </dl>
        )}
      </div>
    </details>
  );
}
