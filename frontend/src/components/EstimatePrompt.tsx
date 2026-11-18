import { useState } from "react";

import { spendingApi } from "../api";
import { errorMessage } from "../lib/format";
import type { RunView } from "../types";

interface Props {
  prId: number;
  run: RunView;
  onDecided: () => void;
}

/** A large PR's analysis waits here, before any model call, for the reviewer to choose. */
export function EstimatePrompt({ prId, run, onDecided }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const estimate = run.estimate;

  const decide = (choice: "all" | "required" | "skip"): void => {
    setBusy(true);
    setError(null);
    spendingApi.decide(prId, run.id, choice).then(
      () => {
        setBusy(false);
        onDecided();
      },
      (err: unknown) => {
        setBusy(false);
        setError(errorMessage(err));
      },
    );
  };

  return (
    <div className="estimate-prompt" role="alert" data-testid="estimate-prompt">
      <p>
        <strong>This analysis may cost about ${estimate ? estimate.usd.toFixed(2) : "?"}.</strong>{" "}
        {estimate && (
          <span className="small">
            About {Math.round(estimate.pack_tokens / 1000)}k tokens of context for up to {estimate.agents} agents, and up to{" "}
            {estimate.verifications} verifications. It stops at its cap of ${(run.cost_cap ?? 0).toFixed(2)} either way.
          </span>
        )}
      </p>
      <div className="actions">
        <button type="button" className="primary" disabled={busy} onClick={() => { decide("all"); }}>
          Run everything
        </button>
        <button type="button" disabled={busy} onClick={() => { decide("required"); }}>
          Security and correctness only
        </button>
        <button type="button" disabled={busy} onClick={() => { decide("skip"); }}>
          Skip
        </button>
        {error && <span className="error small">{error}</span>}
      </div>
    </div>
  );
}
