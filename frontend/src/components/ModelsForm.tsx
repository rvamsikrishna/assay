import { useState } from "react";

import { modelsApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { ModelRole, ModelsView } from "../types";

const ROLES: readonly (readonly [ModelRole, string, string])[] = [
  ["small", "Small tasks", "Triage, merging findings, re-checks, verdict sentences"],
  [
    "specialist",
    "Reviewers",
    "The specialist agents, explanations, diagrams, chat, drafts, and checking medium findings together",
  ],
  ["combined", "Combined reviewers", "Reviewers asked together in one call, at low and medium review effort"],
  [
    "deep",
    "Deep reviews",
    "With Auto review effort: security and correctness on a risky PR, such as one that touches auth or handles transactions, locks, retries, money or tokens. The reviewers' model unless you pick another",
  ],
  ["verifier", "Verification", "Checking high and critical findings against the code"],
  [
    "advisor",
    "Verification advisor",
    "Through Claude Code only: a stronger model the verification consults once before it decides. Pick a cheaper verification model to use one.",
  ],
];

const OTHER = "__other";

/** What a role's dropdown shows: "" follows the default, a suggestion, or OTHER for a typed id. */
function initialPick(view: ModelsView, role: ModelRole): { pick: string; typed: string } {
  const { chosen, model, default: fallback } = view.roles[role];
  if (!chosen || model === fallback) return { pick: "", typed: "" };
  return view.suggestions.includes(model) ? { pick: model, typed: "" } : { pick: OTHER, typed: model };
}

/** Which model each role uses: the default, or one the reviewer picks (an older Claude Code may lack the newest). */
export function ModelsForm({ version }: { version: number }) {
  const current = useResource(() => modelsApi.get(), String(version));
  const [draft, setDraft] = useState<Partial<Record<ModelRole, { pick: string; typed: string }>>>({});
  const [status, setStatus] = useState<string | null>(null);
  if (current.error && !current.data) return <p className="error">{current.error}</p>;
  if (!current.data) return null;
  const data = current.data;
  const state = (role: ModelRole) => draft[role] ?? initialPick(data, role);
  const set = (role: ModelRole, change: Partial<{ pick: string; typed: string }>): void => {
    setDraft({ ...draft, [role]: { ...state(role), ...change } });
    setStatus(null);
  };

  const save = (): void => {
    setStatus(null);
    const models = Object.fromEntries(
      ROLES.map(([role]) => {
        const { pick, typed } = state(role);
        return [role, pick === OTHER ? typed.trim() || null : pick || null];
      }),
    );
    modelsApi.save(models).then(
      () => {
        setDraft({});
        setStatus("Saved. New calls use it; press Test above to check each model works.");
        current.reload();
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <div className="stack models-form">
      <span className="small sub">Model for each kind of work</span>
      <div className="card models-card">
        {ROLES.map(([role, label, what]) => {
          const { pick, typed } = state(role);
          const fallback = data.roles[role].default;
          return (
            <div key={role} className="model-row">
              <div className="stack">
                <b>{label}</b>
                <span className="xs muted">{what}</span>
              </div>
              <div className="row wrap model-pick">
                <select
                  className="select select-sm mono"
                  aria-label={`${label} model`}
                  value={pick}
                  onChange={(e) => {
                    set(role, { pick: e.target.value });
                  }}
                >
                  <option value="">{fallback ? `Default · ${fallback}` : "None"}</option>
                  {data.suggestions
                    .filter((m) => m !== fallback)
                    .map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  <option value={OTHER}>Other model…</option>
                </select>
                {pick === OTHER && (
                  <input
                    className="input input-sm mono"
                    aria-label={`${label} model ID`}
                    placeholder="claude-…"
                    value={typed}
                    onChange={(e) => {
                      set(role, { typed: e.target.value });
                    }}
                  />
                )}
              </div>
            </div>
          );
        })}
      </div>
      <div className="row wrap">
        <button type="button" className="btn btn-sm btn-primary" onClick={save}>
          Save models
        </button>
        {status && (
          <span className="small" role="status">
            {status}
          </span>
        )}
      </div>
    </div>
  );
}
