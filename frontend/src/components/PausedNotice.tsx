import { useState } from "react";

import { api } from "../api";
import { errorMessage } from "../lib/format";
import { pausedMessage } from "../lib/pause";
import { Icon } from "./Icon";

interface Props {
  prId: number;
  runId: number;
  until: string;
  onCancelled: () => void;
}

/** An analysis the plan's usage limit stopped: when it carries on, and a way to stop it for good. */
export function PausedNotice({ prId, runId, until, onCancelled }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const cancel = (): void => {
    setBusy(true);
    setError(null);
    api.cancelRun(prId, runId).then(
      () => {
        setBusy(false);
        onCancelled();
      },
      (err: unknown) => {
        setBusy(false);
        setError(errorMessage(err));
      },
    );
  };

  return (
    <div className="notice notice-warn" role="status" data-testid="paused-notice">
      <Icon name="triangle" />
      <div className="stack">
        <b>{pausedMessage(until)}</b>
        <div className="row">
          <button type="button" className="btn btn-sm" onClick={cancel} disabled={busy}>
            Cancel analysis
          </button>
        </div>
        {error && <span className="small state-error">{error}</span>}
      </div>
    </div>
  );
}
