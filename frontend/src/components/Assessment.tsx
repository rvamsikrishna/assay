import { useState } from "react";

import type { Finding, PrDetail } from "../types";
import { isSetAside, SEVERITY_ORDER } from "../lib/format";
import { FindingCard } from "./FindingCard";

const STATE_LABEL = {
  findings: "Findings",
  clean: "Checked, nothing found",
  not_checked: "Not checked",
  partial: "Partly checked",
} as const;

const SELECTED_BY: Record<string, string> = {
  rule: "Rule",
  triage: "Triage",
  settings: "Settings",
  user: "You",
};

function bySeverity(a: Finding, b: Finding): number {
  return SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity);
}

interface Props {
  detail: PrDetail;
  onChanged: () => void;
  onShowInDiff: (finding: Finding) => void;
}

export function Assessment({ detail, onChanged, onShowInDiff }: Props) {
  const [showSpeculative, setShowSpeculative] = useState(false);
  const findings = detail.findings;
  const visible = findings.filter((f) => !isSetAside(f) && (showSpeculative || f.confidence !== "speculative"));
  const hiddenSpeculative = findings.filter((f) => f.confidence === "speculative" && !isSetAside(f)).length;
  const dismissed = findings.filter((f) => f.state === "dismissed");
  const rejected = findings.filter((f) => f.state === "rejected");
  const ran = detail.agents.filter((a) => a.status !== "skipped");
  const skipped = detail.agents.filter((a) => a.status === "skipped");

  if (!detail.done_run) {
    return <p className="muted">No finished assessment yet.</p>;
  }

  return (
    <div className="assessment">
      {detail.done_run.summary && (
        <section className="summary">
          <h3>Summary</h3>
          <p>{detail.done_run.summary}</p>
        </section>
      )}
      <div className="toolbar">
        <label>
          <input
            type="checkbox"
            checked={showSpeculative}
            onChange={(e) => {
              setShowSpeculative(e.target.checked);
            }}
          />{" "}
          Show speculative findings ({hiddenSpeculative})
        </label>
      </div>
      {detail.headings.map((heading) => {
        const items = visible.filter((f) => f.category === heading.slug).sort(bySeverity);
        return (
          <section key={heading.slug} className={`heading state-${heading.state}`} data-testid={`heading-${heading.slug}`}>
            <h3>
              {heading.label}
              <span className={`heading-state state-${heading.state}`}>
                {STATE_LABEL[heading.state]}
                {heading.finding_count > 0 && ` (${heading.finding_count})`}
              </span>
            </h3>
            {heading.reason && (heading.state === "not_checked" || heading.state === "partial") && (
              <p className="muted small">{heading.reason}</p>
            )}
            {heading.state === "clean" && heading.files_examined.length > 0 && (
              <p className="muted small">Files covered: {heading.files_examined.join(", ")}</p>
            )}
            {items.map((f) => (
              <FindingCard key={f.id} finding={f} onChanged={onChanged} onShowInDiff={onShowInDiff} />
            ))}
          </section>
        );
      })}
      {rejected.length > 0 && (
        <details className="dismissed-list" data-testid="rejected-list">
          <summary>Rejected by verification ({rejected.length})</summary>
          {rejected.map((f) => (
            <FindingCard key={f.id} finding={f} onChanged={onChanged} compact />
          ))}
        </details>
      )}
      {dismissed.length > 0 && (
        <details className="dismissed-list">
          <summary>Dismissed ({dismissed.length})</summary>
          {dismissed.map((f) => (
            <FindingCard key={f.id} finding={f} onChanged={onChanged} compact />
          ))}
        </details>
      )}
      <details className="agents">
        <summary>
          Checks: {ran.length} ran, {skipped.length} skipped
        </summary>
        {detail.merge?.error && <p className="warn small">{detail.merge.error}</p>}
        <table>
          <thead>
            <tr>
              <th>Check</th>
              <th>Status</th>
              <th>Why</th>
              <th>Files</th>
              <th>Not reviewed</th>
              <th>Cost</th>
            </tr>
          </thead>
          <tbody>
            {[...ran, ...skipped].map((a) => (
              <tr key={a.slug} data-testid={`agent-${a.slug}`}>
                <td>
                  {a.name}
                  {a.required && <span className="muted"> (required)</span>}
                </td>
                <td>
                  {a.status}
                  {a.error && <div className="muted small">{a.error}</div>}
                </td>
                <td className="small">
                  <span className="muted">{SELECTED_BY[a.selected_by] ?? a.selected_by}:</span> {a.selection_reason}
                </td>
                <td>{a.files_examined.length}</td>
                <td className="small">
                  {a.files_skipped.map((s) => (
                    <div key={s.path}>
                      <span className="mono">{s.path}</span>: {s.reason}
                    </div>
                  ))}
                </td>
                <td>${a.cost_usd.toFixed(3)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
