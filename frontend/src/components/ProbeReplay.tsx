import { useEffect, useMemo, useState } from "react";

import { api, probeApi } from "../api";
import { errorMessage } from "../lib/format";
import { useKeys } from "../lib/keys";
import { buildFrames, nextCall, stepText } from "../lib/replay";
import type { ProbeRunView } from "../types";
import { Icon } from "./Icon";

const CONTEXT_LINES = 6;

interface Props {
  prId: number;
  runId: number;
  /** Follow the same run on the flow diagram, from this step. */
  onDiagram?: (run: ProbeRunView, step: number) => void;
  onClose: () => void;
  /** Start here (when coming back from the diagram). */
  initialStep?: number;
}

/** A recorded run, step by step: the line it is on, the values so far, and who called it. */
export function ProbeReplay({ prId, runId, onDiagram, onClose, initialStep = 0 }: Props) {
  const [run, setRun] = useState<ProbeRunView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [index, setIndex] = useState(initialStep);
  const [files, setFiles] = useState<Record<string, string[] | null>>({});

  useEffect(() => {
    let cancelled = false;
    probeApi.getRun(runId).then(
      (loaded) => {
        if (!cancelled) setRun(loaded);
      },
      (err: unknown) => {
        if (!cancelled) setError(errorMessage(err));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [runId]);

  const steps = useMemo(() => run?.result?.trace?.steps ?? [], [run]);
  const frames = useMemo(() => buildFrames(steps), [steps]);
  const last = Math.max(0, frames.length - 1);
  const at = Math.min(index, last);
  const frame = frames[at];
  const path = frame?.step.path ?? null;

  useEffect(() => {
    if (path === null || path in files) return;
    let cancelled = false;
    api.getFile(prId, path, "RIGHT").then(
      (content) => {
        if (!cancelled) setFiles((known) => ({ ...known, [path]: content.binary ? null : content.lines }));
      },
      () => {
        if (!cancelled) setFiles((known) => ({ ...known, [path]: null }));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [prId, path, files]);

  const go = (to: number): void => {
    setIndex(Math.max(0, Math.min(last, to)));
  };
  useKeys({
    ArrowRight: () => {
      go(at + 1);
    },
    ArrowLeft: () => {
      go(at - 1);
    },
  });

  if (error) return <p className="error">{error}</p>;
  if (!run) return <p className="muted">Loading the recorded run…</p>;
  const trace = run.result?.trace;
  if (!trace || !frame) {
    return (
      <div className="card card-pad stack">
        <p className="muted">This run has no recorded steps. Turn on “Record each step” on the probe and run it again.</p>
        <div>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            Close the replay
          </button>
        </div>
      </div>
    );
  }

  const lines = path !== null ? files[path] : undefined;
  const line = frame.step.line;
  const start = Math.max(1, line - CONTEXT_LINES);
  const end = lines ? Math.min(lines.length, line + CONTEXT_LINES) : line;
  const collapsed = trace.collapsed.filter((c) => c.path === path);

  return (
    <section className="card card-pad stack probe-replay" aria-label="Replay">
      <div className="row wrap">
        <b>Replay</b>
        <span className="small muted">
          Step {at + 1} of {frames.length}
          {trace.truncated && " (the recording stopped at its limit)"}
        </span>
        <span className="push-end row">
          {onDiagram && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                onDiagram(run, at);
              }}
            >
              Follow it on the diagram
            </button>
          )}
          <button type="button" className="btn btn-sm btn-quiet" onClick={onClose}>
            Close the replay
          </button>
        </span>
      </div>
      <div className="row wrap probe-replay-controls">
        <button type="button" className="btn btn-sm" onClick={() => { go(0); }} disabled={at === 0}>
          First
        </button>
        <button type="button" className="btn btn-sm" onClick={() => { go(nextCall(steps, at, -1)); }} disabled={at === 0}>
          Previous call
        </button>
        <button type="button" className="btn btn-sm" onClick={() => { go(at - 1); }} disabled={at === 0}>
          Back
        </button>
        <button type="button" className="btn btn-sm btn-primary" onClick={() => { go(at + 1); }} disabled={at === last}>
          Next
        </button>
        <button type="button" className="btn btn-sm" onClick={() => { go(nextCall(steps, at, 1)); }} disabled={at === last}>
          Next call
        </button>
        <button type="button" className="btn btn-sm" onClick={() => { go(last); }} disabled={at === last}>
          Last
        </button>
        <input
          className="grow"
          type="range"
          min={0}
          max={last}
          value={at}
          aria-label="Step"
          onChange={(e) => {
            go(Number(e.target.value));
          }}
        />
      </div>
      <div className="probe-replay-body">
        <div className="stack">
          <div className="mono xs muted">
            {frame.step.path}:{line} in {frame.step.function}
          </div>
          {lines === undefined && <p className="small muted">Loading the file…</p>}
          {lines === null && <p className="small muted">The file cannot be shown.</p>}
          {lines && (
            <ol className="probe-code mono" start={start} aria-label="Code at this step">
              {lines.slice(start - 1, end).map((text, offset) => {
                const number = start + offset;
                const here = number === line;
                const hits = collapsed.find((c) => c.line === number);
                return (
                  <li key={number} className={here ? `is-current step-${frame.step.kind}` : ""} aria-current={here ? "step" : undefined}>
                    <span className="probe-code-text">{text || " "}</span>
                    {here && <span className="probe-code-note">{stepText(frame.step)}</span>}
                    {!here && hits && <span className="probe-code-note muted">×{hits.count} more</span>}
                  </li>
                );
              })}
            </ol>
          )}
        </div>
        <aside className="stack">
          <div className="stack">
            <span className="label">Values in {frame.step.function}</span>
            {Object.keys(frame.locals).length === 0 ? (
              <span className="xs muted">None yet.</span>
            ) : (
              <table className="table table-compact mono xs probe-locals">
                <tbody>
                  {Object.entries(frame.locals).map(([name, value]) => (
                    <tr key={name} className={name in frame.step.values ? "is-changed" : ""}>
                      <th scope="row">{name}</th>
                      <td>{value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
          <div className="stack">
            <span className="label">Called from</span>
            <ol className="mono xs probe-stack">
              {[...frame.stack].reverse().map((entry, depth) => (
                <li key={depth}>
                  {entry.function} <span className="muted">{entry.path}:{entry.line}</span>
                </li>
              ))}
            </ol>
          </div>
        </aside>
      </div>
      <details>
        <summary className="row small">
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />Every step</summary>
        <ol className="mono xs probe-steps">
          {frames.map((f) => (
            <li key={f.index} style={{ paddingLeft: `${f.step.depth * 12}px` }}>
              <button
                type="button"
                className={`linkbtn${f.index === at ? " is-current" : ""}`}
                onClick={() => {
                  go(f.index);
                }}
              >
                {stepText(f.step)}
              </button>
            </li>
          ))}
        </ol>
      </details>
    </section>
  );
}
