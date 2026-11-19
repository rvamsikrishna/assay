import { useState } from "react";

import { agentsApi, api } from "../api";
import { navigate } from "../lib/hooks";
import type { AgentView, Finding, PrDetail } from "../types";
import { errorMessage, isSetAside, SEVERITY_ORDER } from "../lib/format";
import { FindingCard } from "./FindingCard";

const STATE_LABEL = {
  findings: "Findings",
  clean: "Checked, nothing found",
  not_checked: "Not checked",
  partial: "Partly checked",
} as const;

function AdjustButton({
  agent,
  overrides,
  onChange,
}: {
  agent: AgentView;
  overrides: { add: string[]; remove: string[] };
  onChange: (next: { add: string[]; remove: string[] }) => void;
}) {
  const without = (list: string[]): string[] => list.filter((s) => s !== agent.slug);
  if (overrides.add.includes(agent.slug)) {
    return (
      <button type="button" className="small" onClick={() => { onChange({ ...overrides, add: without(overrides.add) }); }}>
        Undo add
      </button>
    );
  }
  if (overrides.remove.includes(agent.slug)) {
    return (
      <button type="button" className="small" onClick={() => { onChange({ ...overrides, remove: without(overrides.remove) }); }}>
        Undo remove
      </button>
    );
  }
  return agent.status === "skipped" ? (
    <button type="button" className="small" onClick={() => { onChange({ ...overrides, add: [...overrides.add, agent.slug] }); }}>
      Add to this PR
    </button>
  ) : (
    <button type="button" className="small" onClick={() => { onChange({ ...overrides, remove: [...overrides.remove, agent.slug] }); }}>
      Remove from this PR
    </button>
  );
}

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
  const [showBelow, setShowBelow] = useState(false);
  const allowed = findings.filter((f) => !isSetAside(f) && (showBelow || !f.below_strictness));
  const visible = allowed.filter((f) => showSpeculative || f.confidence !== "speculative");
  const hiddenSpeculative = allowed.filter((f) => f.confidence === "speculative").length;
  const belowCount = findings.filter((f) => !isSetAside(f) && f.below_strictness).length;
  const dismissed = findings.filter((f) => f.state === "dismissed");
  const rejected = findings.filter((f) => f.state === "rejected");
  const fixed = findings.filter((f) => f.state === "fixed");
  const hidden = findings.filter((f) => f.state === "suppressed");
  const [overrides, setOverridesState] = useState(detail.pr.agent_overrides);
  const [adjustError, setAdjustError] = useState<string | null>(null);
  const ranThisWay = (a: AgentView): boolean =>
    a.status === "skipped" ? overrides.add.includes(a.slug) : overrides.remove.includes(a.slug);
  const pending = detail.agents.some(ranThisWay) && detail.pr.run?.status !== "queued" && detail.pr.run?.status !== "running";

  const setOverrides = (next: { add: string[]; remove: string[] }): void => {
    setAdjustError(null);
    agentsApi.setForPr(detail.pr.id, next).then(
      (saved) => {
        setOverridesState(saved);
      },
      (err: unknown) => {
        setAdjustError(errorMessage(err));
      },
    );
  };
  const reanalyse = async (): Promise<void> => {
    try {
      await api.analyse(detail.pr.id);
      onChanged();
    } catch (err: unknown) {
      setAdjustError(errorMessage(err));
    }
  };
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
      {detail.done_run.tracking && (
        <p className="small" data-testid="tracking">
          Since the last analysis: {detail.done_run.tracking.new} new, {detail.done_run.tracking.still_open} still open,{" "}
          {detail.done_run.tracking.fixed} fixed.
        </p>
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
        {belowCount > 0 && (
          <label title={detail.strictness.description}>
            <input
              type="checkbox"
              checked={showBelow}
              onChange={(e) => {
                setShowBelow(e.target.checked);
              }}
            />{" "}
            Show {belowCount} hidden by this repository&apos;s strictness ({detail.strictness.label})
          </label>
        )}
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
      {detail.linked_findings.length > 0 && (
        <section className="linked-findings" data-testid="linked-findings">
          <h3>From linked PRs ({detail.linked_findings.length})</h3>
          <p className="muted small">
            Contract findings raised on another PR in this change set whose other side is in this PR.
          </p>
          {detail.linked_findings.map((f) => (
            <div key={`${f.from_pr.id}:${f.id}`}>
              <p className="small">
                From{" "}
                <a
                  href={`/prs/${f.from_pr.id}`}
                  onClick={(e) => {
                    e.preventDefault();
                    navigate(`/prs/${f.from_pr.id}`);
                  }}
                >
                  {f.from_pr.label}
                </a>{" "}
                <span className="muted">{f.from_pr.title}</span>
              </p>
              <FindingCard finding={f} onChanged={onChanged} compact />
            </div>
          ))}
        </section>
      )}
      {hidden.length > 0 && (
        <details className="dismissed-list" data-testid="hidden-list">
          <summary>Hidden by your rules ({hidden.length})</summary>
          {hidden.map((f) => (
            <FindingCard key={f.id} finding={f} onChanged={onChanged} compact />
          ))}
        </details>
      )}
      {fixed.length > 0 && (
        <details className="dismissed-list" data-testid="fixed-list">
          <summary>Fixed since the last analysis ({fixed.length})</summary>
          {fixed.map((f) => (
            <FindingCard key={f.id} finding={f} onChanged={onChanged} compact />
          ))}
        </details>
      )}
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
        {detail.done_run.incremental && (
          <p className="small" data-testid="incremental">
            Re-analysis after new commits: re-checked {detail.done_run.incremental.changed.length} changed file(s) and
            kept the results for {detail.done_run.incremental.unchanged_count} unchanged file(s).
          </p>
        )}
        {pending && (
          <p className="small" data-testid="overrides-pending">
            Your changes to the checks apply from the next analysis.{" "}
            <button type="button" onClick={() => void reanalyse()}>
              Re-analyse now
            </button>
            {adjustError && <span className="error"> {adjustError}</span>}
          </p>
        )}
        <table>
          <thead>
            <tr>
              <th>Check</th>
              <th>Status</th>
              <th>Why</th>
              <th>Files</th>
              <th>Not reviewed</th>
              <th>Cost</th>
              <th>This PR</th>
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
                <td>
                  {a.files_examined.length}
                  {a.files_carried.length > 0 && (
                    <div className="muted small" title={a.files_carried.join(", ")}>
                      {a.files_carried.length} kept from the last analysis
                    </div>
                  )}
                </td>
                <td className="small">
                  {a.files_skipped.map((s) => (
                    <div key={s.path}>
                      <span className="mono">{s.path}</span>: {s.reason}
                    </div>
                  ))}
                </td>
                <td>${a.cost_usd.toFixed(3)}</td>
                <td>{a.adjustable && <AdjustButton agent={a} overrides={overrides} onChange={setOverrides} />}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
