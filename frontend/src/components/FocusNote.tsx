import { useState } from "react";

import { api } from "../api";
import { errorMessage } from "../lib/format";
import type { PrSummary } from "../types";
import { Icon } from "./Icon";

/**
 * What the reviewers should focus on in this PR: your note, and the feature's if the PR is
 * part of one. Saved notes apply from the next analysis.
 */
export function FocusNote({ pr, onChanged }: { pr: PrSummary; onChanged: () => void }) {
  const [text, setText] = useState(pr.review_note);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const save = (): void => {
    setError(null);
    api.setReviewNote(pr.id, text).then(
      () => {
        setSaved(true);
        onChanged();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };
  const featureNote = pr.feature?.note ?? "";
  return (
    <details className="focus-note" open={Boolean(pr.review_note || featureNote) || undefined}>
      <summary className="row small">
        <Icon name="chevron-right" size="sm" className="disclosure-icon" />
        Focus for the reviewers
        {pr.review_note || featureNote ? "" : <span className="muted"> (none)</span>}
      </summary>
      <div className="stack card card-pad">
        {featureNote && (
          <p className="small">
            <span className="sub">From the {pr.feature?.kind === "batch" ? "batch" : "feature"}: </span>
            {featureNote}
          </p>
        )}
        <textarea
          className="input"
          aria-label="Focus note for this PR"
          rows={2}
          maxLength={5000}
          placeholder="What should the reviewers look at closely in this PR?"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setSaved(false);
          }}
        />
        <div className="row wrap">
          <button type="button" className="btn btn-sm" disabled={text === pr.review_note} onClick={save}>
            Save
          </button>
          {saved && text === pr.review_note && <span className="small sub">Saved. Re-analyse to use it.</span>}
          {error && <span className="error small">{error}</span>}
        </div>
      </div>
    </details>
  );
}
