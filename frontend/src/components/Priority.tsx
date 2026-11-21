import { useState } from "react";

import { api } from "../api";
import { capitalise, errorMessage } from "../lib/format";
import { dueLabel, dueState, PRIORITY_ORDER } from "../lib/prList";
import type { Priority, PrSummary } from "../types";

/** Your priority, read-only: a coloured pill (Normal stays quiet). */
export function PriorityBadge({ priority }: { priority: Priority }) {
  return <span className={`priority-badge priority-${priority}`}>{capitalise(priority)}</span>;
}

/** "by Fri 22 Nov", amber on the day and red after it; nothing when no date is set. */
export function DueDate({ dueOn, today }: { dueOn: string | null; today: string }) {
  const state = dueState(dueOn, today);
  if (dueOn === null || state === null) return null;
  return (
    <span className={`due-text due-${state}`} title="The day you mean to have reviewed it by">
      {dueLabel(dueOn, today)}
    </span>
  );
}

/** Setting both on the PR page. */
export function PriorityFields({ pr, today, onChanged }: { pr: PrSummary; today: string; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const save = (change: Promise<unknown>): void => {
    setError(null);
    change.then(onChanged, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  return (
    <div className="row wrap priority-fields">
      <label className="row small sub">
        <span className="meta-label">Priority</span>
        <select
          className={`select select-sm priority priority-${pr.priority}`}
          value={pr.priority}
          onChange={(e) => {
            save(api.setPriority(pr.id, e.target.value as Priority));
          }}
        >
          {PRIORITY_ORDER.map((p) => (
            <option key={p} value={p}>
              {capitalise(p)}
            </option>
          ))}
        </select>
      </label>
      <label className="row small sub">
        Review by
        <input
          type="date"
          className="input input-sm"
          value={pr.due_on ?? ""}
          onChange={(e) => {
            save(api.setDue(pr.id, e.target.value || null));
          }}
        />
      </label>
      {pr.due_on && (
        <button
          type="button"
          className="linkbtn small"
          onClick={() => {
            save(api.setDue(pr.id, null));
          }}
        >
          Clear date
        </button>
      )}
      <DueDate dueOn={pr.due_on} today={today} />
      {error && <span className="error small">{error}</span>}
    </div>
  );
}
