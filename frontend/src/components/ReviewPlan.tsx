// The review plan of the finished analysis: where a planning pass told the reviewers to look.

import { capitalise } from "../lib/format";
import type { ReviewPlanView } from "../types";
import { SeverityBadge } from "./Badges";
import { Icon } from "./Icon";

export function ReviewPlan({ plan }: { plan: ReviewPlanView | null }) {
  if (!plan) return null;
  return (
    <details className="card set-aside" data-testid="review-plan">
      <summary>
        <Icon name="chevron-right" size="sm" className="disclosure-icon" />
        {plan.written ? `Review plan (${String(plan.risks.length)} risk${plan.risks.length === 1 ? "" : "s"})` : "Review plan: none"}
      </summary>
      <div className="stack set-aside-body">
        {plan.auto && (
          <p className="small sub">
            Review effort {plan.level}, chosen by Auto: {plan.auto}.
          </p>
        )}
        {plan.deep && (
          <p className="small sub">
            {capitalise(plan.deep.agents.join(" and "))} reviewed on {plan.deep.model}: {plan.deep.reason}.
          </p>
        )}
        {plan.written ? (
          <>
            <p className="small sub">
              Written before the reviewers started, as a guide to where to look. Every file was still reviewed.
            </p>
            {/* Model text: plain text only. */}
            {plan.summary && <p>{plan.summary}</p>}
            {plan.risks.length > 0 && (
              <ul aria-label="Risks by file">
                {plan.risks.map((risk, index) => (
                  <li key={`${risk.path}-${String(index)}`}>
                    <SeverityBadge severity={risk.severity} /> <code>{risk.path}</code>: {risk.risk}
                  </li>
                ))}
              </ul>
            )}
          </>
        ) : (
          <p className="small">No plan was written: {plan.reason}.</p>
        )}
      </div>
    </details>
  );
}
