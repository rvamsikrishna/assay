import { useState } from "react";

import { modelsApi, repoModelsApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { ModelRole, RepoModelRole, RoleModel } from "../types";

type RoleRow<R extends string> = readonly [R, string, string];

const ROLES: readonly RoleRow<ModelRole>[] = [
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

// Small tasks are cheap work, the same for every repository.
const REPO_ROLES = ROLES.filter((row): row is RoleRow<RepoModelRole> => row[0] !== "small");

const OTHER = "__other";

interface Pick {
  pick: string;
  typed: string;
}

interface View<R extends string> {
  roles: Record<R, RoleModel>;
  suggestions: string[];
}

/** What a role's dropdown shows: "" follows the default, a suggestion, or OTHER for a typed id. */
function initialPick<R extends string>(view: View<R>, role: R): Pick {
  const { chosen, model, default: fallback } = view.roles[role];
  if (!chosen || model === fallback) return { pick: "", typed: "" };
  return view.suggestions.includes(model) ? { pick: model, typed: "" } : { pick: OTHER, typed: model };
}

/** A model per role: the default, or one the reviewer picks or types. */
function ModelPicker<R extends string>({
  view,
  roles,
  defaultText,
  savedText,
  saveLabel,
  save,
  onSaved,
}: {
  view: View<R>;
  roles: readonly RoleRow<R>[];
  defaultText: (model: string) => string;
  savedText: string;
  saveLabel: string;
  save: (models: Record<string, string | null>) => Promise<unknown>;
  onSaved: () => void;
}) {
  const [draft, setDraft] = useState<Partial<Record<R, Pick>>>({});
  const [status, setStatus] = useState<string | null>(null);
  const state = (role: R): Pick => draft[role] ?? initialPick(view, role);
  const set = (role: R, change: Partial<Pick>): void => {
    setDraft({ ...draft, [role]: { ...state(role), ...change } });
    setStatus(null);
  };

  const submit = (): void => {
    setStatus(null);
    const models = Object.fromEntries(
      roles.map(([role]) => {
        const { pick, typed } = state(role);
        return [role, pick === OTHER ? typed.trim() || null : pick || null];
      }),
    );
    save(models).then(
      () => {
        setDraft({});
        setStatus(savedText);
        onSaved();
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <>
      <div className="card models-card">
        {roles.map(([role, label, what]) => {
          const { pick, typed } = state(role);
          const fallback = view.roles[role].default;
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
                  <option value="">{defaultText(fallback)}</option>
                  {view.suggestions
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
        <button type="button" className="btn btn-sm btn-primary" onClick={submit}>
          {saveLabel}
        </button>
        {status && (
          <span className="small" role="status">
            {status}
          </span>
        )}
      </div>
    </>
  );
}

/** Which model each role uses: the default, or one the reviewer picks (an older Claude Code may lack the newest). */
export function ModelsForm({ version }: { version: number }) {
  const current = useResource(() => modelsApi.get(), String(version));
  if (current.error && !current.data) return <p className="error">{current.error}</p>;
  if (!current.data) return null;
  return (
    <div className="stack models-form">
      <span className="small sub">Model for each kind of work</span>
      <ModelPicker
        view={current.data}
        roles={ROLES}
        defaultText={(model) => (model ? `Default · ${model}` : "None")}
        savedText="Saved. New calls use it; press Test above to check each model works."
        saveLabel="Save models"
        save={modelsApi.save}
        onSaved={current.reload}
      />
    </div>
  );
}

/** The repository's own model for a role, in place of Settings > Models. */
export function RepoModelsForm({ repoId, version }: { repoId: number; version: number }) {
  const current = useResource(() => repoModelsApi.get(repoId), `${repoId}:${version}`);
  if (current.error && !current.data) return <p className="error">{current.error}</p>;
  if (!current.data) return null;
  return (
    <div className="stack models-form">
      <ModelPicker
        view={current.data}
        roles={REPO_ROLES}
        defaultText={(model) => `Use default · ${model || "None"}`}
        savedText="Saved. The next analysis of this repository uses them."
        saveLabel="Save repository models"
        save={(models) => repoModelsApi.save(repoId, models)}
        onSaved={current.reload}
      />
    </div>
  );
}
