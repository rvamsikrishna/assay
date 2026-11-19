import { useState } from "react";

import { rulesApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { DismissalRuleView } from "../types";

function RuleRow({ rule, onChanged }: { rule: DismissalRuleView; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const run = (action: Promise<unknown>): void => {
    setError(null);
    action.then(onChanged, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  return (
    <tr data-testid={`rule-${rule.id}`} className={rule.enabled ? "" : "muted"}>
      <td>
        {rule.description}
        {rule.reason && <div className="muted small">{rule.reason}</div>}
        <div className="muted small">Made from: {rule.example_title}</div>
      </td>
      <td>{rule.hits}</td>
      <td className="small">{rule.last_hit_at ? new Date(rule.last_hit_at).toLocaleDateString() : "never"}</td>
      <td>
        <label>
          <input
            type="checkbox"
            aria-label={`Rule ${rule.id} on`}
            checked={rule.enabled}
            onChange={(e) => {
              run(rulesApi.update(rule.id, { enabled: e.target.checked }));
            }}
          />{" "}
          on
        </label>
      </td>
      <td>
        <button
          type="button"
          onClick={() => {
            run(rulesApi.remove(rule.id));
          }}
        >
          Delete
        </button>
        {error && <div className="error small">{error}</div>}
      </td>
    </tr>
  );
}

/** Every dismissal rule: what it hides, how often it has, and switches to turn it off or delete it. */
export function Rules({ version }: { version: number }) {
  const rules = useResource(() => rulesApi.list(), String(version));
  return (
    <main className="page">
      <h2>Rules</h2>
      <p className="muted small">
        Made with "Don't raise this here again" on a finding. Matching findings are hidden from the next analysis on,
        still counted and listed under "Hidden by your rules"; a confirmed high or critical finding is never hidden.
        Changes apply from the next analysis.
      </p>
      {rules.error && <p className="error">{rules.error}</p>}
      {rules.data?.length === 0 && <p className="muted">No rules yet.</p>}
      {rules.data && rules.data.length > 0 && (
        <table className="pr-table">
          <thead>
            <tr>
              <th>Hides</th>
              <th>Hidden</th>
              <th>Last</th>
              <th>On</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rules.data.map((rule) => (
              <RuleRow key={rule.id} rule={rule} onChanged={rules.reload} />
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}
