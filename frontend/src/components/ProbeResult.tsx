import { useState } from "react";

import { probeApi } from "../api";
import { errorMessage } from "../lib/format";
import { outcomeText, stubForReachOut, whereText } from "../lib/probe";
import type { ProbeRunView, ProbeStub } from "../types";
import { Icon } from "./Icon";

export function VerdictTag({ run }: { run: ProbeRunView }) {
  if (run.status === "queued" || run.status === "running") {
    return <span className="tag tag-info">{run.status === "queued" ? "Waiting" : "Running…"}</span>;
  }
  if (run.status === "failed") return <span className="tag tag-warn">Could not run</span>;
  if (run.verdict === "pass") return <span className="tag tag-ok">Pass</span>;
  if (run.verdict === "fail") return <span className="tag tag-error">Fail</span>;
  return <span className="tag">Ran</span>;
}

interface Props {
  run: ProbeRunView;
  language: string;
  /** Older than the commit under review. */
  stale: boolean;
  /** Add a stub to the probe, to try again without that reach-out. */
  onStub: (stub: ProbeStub) => void;
  onReplay: (runId: number) => void;
}

/** What a run did: the outcome, against what you expected, and everything it touched. */
export function ProbeResult({ run, language, stale, onStub, onReplay }: Props) {
  const [log, setLog] = useState<string | null>(null);
  const [test, setTest] = useState<{ filename: string; code: string } | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const result = run.result;

  if (run.status === "queued" || run.status === "running") {
    return <p className="small muted probe-result">{run.status === "queued" ? "Waiting for the sandbox…" : "Running in the sandbox…"}</p>;
  }
  if (run.status === "failed" || !result) {
    return (
      <div className="notice notice-error probe-result" role="status">
        <Icon name="x-circle" />
        <div className="stack">
          <b>{run.error ?? "The sandbox could not run it."}</b>
          <div>
            <button
              type="button"
              className="btn btn-sm btn-quiet"
              onClick={() => {
                probeApi.getRun(run.id).then(
                  (full) => {
                    setLog(full.log || "(no install log)");
                  },
                  (err: unknown) => {
                    setLog(errorMessage(err));
                  },
                );
              }}
            >
              Install log
            </button>
          </div>
          {log !== null && <pre className="code-block probe-log">{log}</pre>}
        </div>
      </div>
    );
  }

  const where = whereText(result.exception?.where);
  const draft = (): void => {
    setMessage(null);
    probeApi.asDraft(run.id).then(
      (made) => {
        setMessage(`Drafted on ${made.path}:${made.line}. Find it in the Review tab, not yet selected.`);
      },
      (err: unknown) => {
        setMessage(errorMessage(err));
      },
    );
  };
  const copyTest = (): void => {
    setMessage(null);
    probeApi.asTest(run.id).then(
      (made) => {
        setTest(made);
        navigator.clipboard.writeText(made.code).then(
          () => {
            setMessage(`Copied. Save it as ${made.filename}.`);
          },
          () => {
            setMessage(`Select the code below and save it as ${made.filename}.`);
          },
        );
      },
      (err: unknown) => {
        setMessage(errorMessage(err));
      },
    );
  };

  return (
    <div className="stack probe-result" data-testid={`probe-result-${run.probe_id}`}>
      <div className="row wrap">
        <b className={result.status === "returned" ? "" : "state-error"}>{outcomeText(result)}</b>
        {where && <span className="mono xs">at {where}</span>}
        <span className="xs muted">{result.duration_ms} ms</span>
        {stale && <span className="tag tag-warn">At an older commit</span>}
      </div>
      {run.reasons.length > 0 && (
        <ul className="small probe-reasons">
          {run.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      )}
      {result.status === "returned" && result.value && (
        <pre className="code-block probe-value" aria-label="Returned value">
          {result.value.repr}
        </pre>
      )}
      {result.calls.length > 0 && (
        <div className="stack">
          <span className="label">Calls to stubs ({result.calls.length})</span>
          <ul className="mono xs probe-calls">
            {result.calls.slice(0, 50).map((call, index) => (
              <li key={index}>{call.call}</li>
            ))}
          </ul>
          <span className="xs muted">Stubbed: these did not really run.</span>
        </div>
      )}
      {result.blocked.length > 0 && (
        <div className="notice notice-warn stack">
          <b>It reached for the network, which the sandbox does not have.</b>
          <ul className="small">
            {result.blocked.map((blocked, index) => {
              const stub = stubForReachOut(blocked, language);
              return (
                <li key={index} className="row wrap">
                  <span>
                    <span className="mono">{blocked.function || "Loading the module"}</span>
                    {blocked.where && <span className="mono xs"> ({whereText(blocked.where)})</span>} tried to reach{" "}
                    <span className="mono">
                      {blocked.host}
                      {blocked.port ? `:${blocked.port}` : ""}
                    </span>
                  </span>
                  {stub && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        onStub(stub);
                      }}
                    >
                      Stub {blocked.function}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {result.exception?.traceback && (
        <details>
          <summary className="row small">
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />Traceback</summary>
          <pre className="code-block">{result.exception.traceback}</pre>
        </details>
      )}
      {result.stdout && (
        <details>
          <summary className="row small">
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />Printed output</summary>
          <pre className="code-block">{result.stdout}</pre>
        </details>
      )}
      {result.stderr && (
        <details>
          <summary className="row small">
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />Error output</summary>
          <pre className="code-block">{result.stderr}</pre>
        </details>
      )}
      <div className="row wrap">
        {result.has_trace && (
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              onReplay(run.id);
            }}
          >
            Replay step by step
          </button>
        )}
        <button type="button" className="btn btn-sm btn-quiet" onClick={draft}>
          Draft a review comment
        </button>
        <button type="button" className="btn btn-sm btn-quiet" onClick={copyTest}>
          Copy as a test
        </button>
        {run.environment && <span className="xs muted push-end">{run.environment}</span>}
      </div>
      {message && (
        <p className="small" role="status">
          {message}
        </p>
      )}
      {test && (
        <pre className="code-block" aria-label="Test code">
          {test.code}
        </pre>
      )}
    </div>
  );
}
