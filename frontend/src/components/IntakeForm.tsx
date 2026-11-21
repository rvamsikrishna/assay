import { useState } from "react";

import { intakeApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import { intakeSummary } from "../lib/updates";

/** Whether PRs requesting your review are added and analysed without you pasting them. */
export function IntakeForm({ version }: { version: number }) {
  const current = useResource(() => intakeApi.get(), String(version));
  const [repos, setRepos] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  if (current.error && !current.data) return <p className="error">{current.error}</p>;
  if (!current.data) return null;
  const data = current.data;
  const repoText = repos ?? data.repos.join("\n");

  const save = (enabled: boolean): void => {
    setMessage(null);
    const list = repoText
      .split(/[\s,]+/)
      .map((r) => r.trim())
      .filter(Boolean);
    intakeApi.save({ enabled, repos: list }).then(
      () => {
        setRepos(null);
        setMessage(enabled ? "Saved. Looking for review requests now." : "Saved.");
        current.reload();
      },
      (err: unknown) => {
        setMessage(errorMessage(err));
      },
    );
  };

  return (
    <div className="stack intake-form">
      <p className="muted small">
        At each check for new commits (set on the dashboard), look for open PRs where your review is requested and
        analyse the ones not here yet. Each analysis follows your spending limits, and at most five are added per check.
        Drafts wait until they are ready; PRs you already have, or set aside, are left alone.
      </p>
      <label className="check">
        <input
          type="checkbox"
          checked={data.enabled}
          onChange={(e) => {
            save(e.target.checked);
          }}
        />
        Add and analyse PRs where my review is requested
      </label>
      <label className="intake-repos">
        Only these repositories <span className="muted small">(owner/name, one per line; empty means any)</span>
        <textarea
          aria-label="Only these repositories"
          rows={3}
          placeholder="acme/shop"
          value={repoText}
          onChange={(e) => {
            setRepos(e.target.value);
          }}
        />
      </label>
      <div className="actions">
        <button
          type="button"
          disabled={repos === null}
          onClick={() => {
            save(data.enabled);
          }}
        >
          Save repositories
        </button>
        {message && (
          <span className="small" role="status">
            {message}
          </span>
        )}
      </div>
      <p className="muted small">
        {data.owners.length > 0
          ? `Searched with your read token for ${data.owners.join(", ")}; PRs under other owners are skipped.`
          : "No GitHub read token is set up yet: run uv run assay secrets setup."}
      </p>
      {data.status && <p className="small">{intakeSummary(data.status)}</p>}
      {data.status?.errors.map((error) => (
        <p key={error} className="error small">
          {error}
        </p>
      ))}
    </div>
  );
}
