import { useState } from "react";

import { reviewDefaultsApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import { USE_DEFAULT } from "../lib/reviewDefaults";
import type { ReviewDefaults } from "../types";
import { LevelChoice } from "./ReviewChoices";

/** How every repository is reviewed unless its own settings say otherwise. */
export function ReviewDefaultsForm({ version }: { version: number }) {
  const current = useResource(() => reviewDefaultsApi.get(), String(version));
  const [draft, setDraft] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  if (current.error && !current.data) return <p className="error">{current.error}</p>;
  if (!current.data) return null;
  const data = current.data;
  const instructions = draft ?? data.instructions;

  const save = (changes: Partial<ReviewDefaults>, saved?: string): void => {
    setStatus(null);
    reviewDefaultsApi.save(changes).then(
      () => {
        if (changes.instructions !== undefined) setDraft(null);
        if (saved) setStatus(saved);
        current.reload();
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <div className="stack review-defaults">
      <p className="muted small">
        Every repository uses these until you choose otherwise on its own page (Repositories tab). Changing a default
        changes every repository that follows it, from the next analysis.
      </p>
      <h3>Instructions for every repository</h3>
      <p className="muted small">
        Reviews, explanations, drafts and chat in every repository follow them, before the repository's own.
      </p>
      <textarea
        aria-label="Instructions for every repository"
        value={instructions}
        rows={4}
        onChange={(e) => {
          setDraft(e.target.value);
        }}
      />
      <div className="actions">
        <button
          type="button"
          className="primary"
          disabled={draft === null}
          onClick={() => {
            save({ instructions }, "Saved. The next analysis uses them.");
          }}
        >
          Save default instructions
        </button>
        {status && (
          <span className="small" role="status">
            {status}
          </span>
        )}
      </div>
      <h3>Strictness</h3>
      <LevelChoice
        label="Default strictness"
        name="default-strictness"
        levels={data.strictness_levels}
        value={data.strictness}
        onChoose={(strictness) => {
          if (strictness !== USE_DEFAULT) save({ strictness });
        }}
      />
      <h3>Review effort</h3>
      <LevelChoice
        label="Default review effort"
        name="default-effort"
        levels={data.effort_levels}
        value={data.effort}
        onChoose={(effort) => {
          if (effort !== USE_DEFAULT) save({ effort });
        }}
      />
      <h3>Files</h3>
      <label>
        <input
          type="checkbox"
          checked={data.checklists}
          onChange={(e) => {
            save({ checklists: e.target.checked });
          }}
        />{" "}
        Use language checklists
      </label>
      <label>
        <input
          type="checkbox"
          checked={data.test_files}
          onChange={(e) => {
            save({ test_files: e.target.checked });
          }}
        />{" "}
        Review test and spec files
      </label>
    </div>
  );
}
