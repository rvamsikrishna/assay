import { useState } from "react";

import { api } from "../api";
import { errorMessage } from "../lib/format";
import type { DismissReason } from "../types";

const REASONS: { value: DismissReason; label: string }[] = [
  { value: "wrong", label: "Wrong" },
  { value: "not_worth_raising", label: "Not worth raising" },
  { value: "duplicate", label: "Duplicate" },
  { value: "style", label: "Style" },
];

interface Props {
  finding: { id: number; title: string };
  onChanged: () => void;
  onClose: () => void;
}

/**
 * Shown after a dismissal: say why in one click, or undo it. The reason is optional; it records
 * what to flag less, so "wrong" (a false finding) is kept apart from "not worth raising".
 */
export function DismissedNotice({ finding, onChanged, onClose }: Props) {
  const [noted, setNoted] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const give = (reason: DismissReason, label: string): void => {
    setError(null);
    api.setFindingState(finding.id, "dismissed", reason).then(
      () => {
        setNoted(label);
        onChanged();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };
  const undo = (): void => {
    setError(null);
    api.setFindingState(finding.id, "open").then(
      () => {
        onChanged();
        onClose();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };

  return (
    <div className="card card-pad row wrap dismissed-notice" role="status" data-testid="dismissed-notice">
      <span className="small">
        Dismissed <b>{finding.title}</b>.{noted ? ` Noted: ${noted.toLowerCase()}.` : " Why?"}
      </span>
      {!noted && (
        <span className="row wrap" role="group" aria-label="Why it was dismissed">
          {REASONS.map((r) => (
            <button
              key={r.value}
              type="button"
              className="btn btn-sm btn-quiet"
              onClick={() => {
                give(r.value, r.label);
              }}
            >
              {r.label}
            </button>
          ))}
        </span>
      )}
      <button type="button" className="btn btn-sm" onClick={undo}>
        Undo
      </button>
      <button type="button" className="linkbtn xs" aria-label="Close this notice" onClick={onClose}>
        Close
      </button>
      {error && <span className="error small">{error}</span>}
    </div>
  );
}
