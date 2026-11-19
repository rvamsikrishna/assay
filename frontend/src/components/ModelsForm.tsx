import { useState } from "react";

import { modelsApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { ModelRole } from "../types";

const ROLES: readonly (readonly [ModelRole, string, string])[] = [
  ["small", "Small tasks", "triage, merging findings, re-checks, verdict sentences"],
  ["specialist", "Reviewers", "the specialist agents, explanations, diagrams, chat and drafts"],
  ["verifier", "Verification", "checking each finding against the code"],
];

/** Which model each role uses: the default, or one the reviewer picks (an older Claude Code may lack the newest). */
export function ModelsForm({ version }: { version: number }) {
  const current = useResource(() => modelsApi.get(), String(version));
  const [draft, setDraft] = useState<Partial<Record<ModelRole, string>>>({});
  const [status, setStatus] = useState<string | null>(null);
  if (current.error && !current.data) return <p className="error">{current.error}</p>;
  if (!current.data) return null;
  const data = current.data;
  const value = (role: ModelRole): string => draft[role] ?? (data.roles[role].chosen ? data.roles[role].model : "");

  const save = (): void => {
    setStatus(null);
    const models = Object.fromEntries(ROLES.map(([role]) => [role, value(role).trim() || null]));
    modelsApi.save(models).then(
      () => {
        setDraft({});
        setStatus("Saved. New calls use it; press Test to check each model works.");
        current.reload();
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <div className="models-form">
      <datalist id="model-suggestions">
        {data.suggestions.map((model) => (
          <option key={model} value={model} />
        ))}
      </datalist>
      {ROLES.map(([role, label, what]) => (
        <label key={role} className="model-row">
          <span>
            <strong>{label}</strong> <span className="muted small">({what})</span>
          </span>
          <input
            aria-label={`${label} model`}
            list="model-suggestions"
            placeholder={`default: ${data.roles[role].default}`}
            value={value(role)}
            onChange={(e) => {
              setDraft({ ...draft, [role]: e.target.value });
            }}
          />
        </label>
      ))}
      <div className="actions">
        <button type="button" onClick={save}>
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
