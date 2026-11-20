import { useState } from "react";

import { probeApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import { callText, expectText, functionKey, groupFunctions } from "../lib/probe";
import type { ProbeFields, ProbeFunction, ProbePanel, ProbeRunView, ProbeStub, ProbeTargetView, ProbeView } from "../types";
import { Icon } from "./Icon";
import { DefaultStubs, ProbeEditor } from "./ProbeEditor";
import { ProbeReplay } from "./ProbeReplay";
import { ProbeResult, VerdictTag } from "./ProbeResult";

export interface ProbeFocus {
  path: string;
  nonce: number;
}

interface Props {
  prId: number;
  repoName: string;
  version: number;
  /** A file to open at: its first changed function is picked. */
  focus: ProbeFocus | null;
  /** The replay to show, and the step it is on. */
  replay: { runId: number; step: number } | null;
  onReplay: (replay: { runId: number; step: number } | null) => void;
  onDiagram: (run: ProbeRunView, step: number) => void;
}

const ORIGIN_WORDS: Record<ProbeView["origin"], string> = {
  manual: "yours",
  typed: "from your words",
  suggested: "suggested",
};

function initialKey(panel: ProbePanel | null, focus: ProbeFocus | null): string | null {
  if (!panel) return null;
  const inFile = focus ? panel.functions.filter((f) => f.path === focus.path && !f.blocked) : [];
  const pick = inFile.find((f) => f.changed) ?? inFile[0] ?? panel.functions.find((f) => f.changed && !f.blocked);
  return pick ? functionKey(pick.path, pick.qualname) : null;
}

/** Call a changed function in a sandbox, with arguments you choose or the model suggests. */
export function ProbeTab({ prId, repoName, version, focus, replay, onReplay, onDiagram }: Props) {
  const panel = useResource(() => probeApi.panel(prId), `${prId}:${version}`);
  // The function you picked, and the diff request it was picked after: opening the tab from
  // the diff again picks a function in that file instead.
  const [picked, setPicked] = useState<{ key: string; nonce: number } | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const focusNonce = focus?.nonce ?? 0;

  if (panel.error && !panel.data) return <p className="notice notice-error">{panel.error}</p>;
  if (!panel.data) return <p className="muted">Loading…</p>;
  const data = panel.data;
  const selectedKey = picked?.nonce === focusNonce ? picked.key : initialKey(data, focus);
  const selected = data.functions.find((f) => functionKey(f.path, f.qualname) === selectedKey) ?? null;
  const target = selected ? data.targets.find((t) => t.path === selected.path && t.qualname === selected.qualname) ?? null : null;
  const groups = groupFunctions(data.functions, showAll);
  const unchanged = data.functions.filter((f) => !f.changed).length;

  const allow = (): void => {
    setError(null);
    probeApi.setRepo(data.repo_id, true).then(panel.reload, (err: unknown) => {
      setError(errorMessage(err));
    });
  };

  return (
    <div className="stack probe-tab">
      <p className="small sub">
        Call a function from this PR in a sandbox with your own arguments or suggested ones, and see what it returns, raises
        and calls. The sandbox has no network and no access to your files or secrets; outside services are stubbed.
      </p>
      {!data.enabled && (
        <div className="notice notice-warn" role="status">
          <Icon name="triangle" />
          <div className="stack">
            <b>Running code is off for {repoName}.</b>
            <span className="small">
              Probing runs this PR&apos;s code. It stays in the sandbox, but it is still someone else&apos;s code: allow it
              for repositories you trust. You can change this in Settings &gt; Probing.
            </span>
            <div>
              <button type="button" className="btn btn-sm" onClick={allow}>
                Allow running code from {repoName}
              </button>
            </div>
          </div>
        </div>
      )}
      {!data.backend.ok && (
        <p className="notice notice-error" role="status">
          <Icon name="x-circle" />
          <span>
            <b>The sandbox ({data.backend.label}) is not ready:</b> {data.backend.detail}
          </span>
        </p>
      )}
      {error && <p className="error small">{error}</p>}
      {data.functions.length === 0 ? (
        <p className="muted">No functions in this PR&apos;s changed files can be probed. Python and TypeScript are supported.</p>
      ) : (
        <div className="two-col probe-layout">
          <nav className="card col-side stack probe-functions" aria-label="Functions">
            {groups.map(([path, functions]) => (
              <div key={path} className="stack">
                <span className="mono xs muted">{path}</span>
                <ul className="stack">
                  {functions.map((fn) => {
                    const key = functionKey(fn.path, fn.qualname);
                    const probed = data.targets.find((t) => t.path === fn.path && t.qualname === fn.qualname);
                    return (
                      <li key={key}>
                        <button
                          type="button"
                          className={`probe-function${key === selectedKey ? " is-selected" : ""}`}
                          aria-current={key === selectedKey ? "true" : undefined}
                          disabled={Boolean(fn.blocked)}
                          title={fn.blocked ? `Cannot be probed: ${fn.blocked}` : fn.signature}
                          onClick={() => {
                            setPicked({ key, nonce: focusNonce });
                          }}
                        >
                          <span className="mono small">{fn.qualname}</span>
                          <span className="xs muted">
                            line {fn.line}
                            {fn.changed ? " · changed" : ""}
                            {fn.blocked ? ` · ${fn.blocked}` : ""}
                            {probed && probed.probes.length > 0 ? ` · ${probed.probes.length} probe${probed.probes.length === 1 ? "" : "s"}` : ""}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))}
            {unchanged > 0 && (
              <label className="check xs">
                <input
                  type="checkbox"
                  checked={showAll}
                  onChange={(e) => {
                    setShowAll(e.target.checked);
                  }}
                />
                Include {unchanged} unchanged function{unchanged === 1 ? "" : "s"} in these files
              </label>
            )}
          </nav>
          <div className="col-main stack">
            {replay && (
              <ProbeReplay
                key={replay.runId}
                prId={prId}
                runId={replay.runId}
                initialStep={replay.step}
                onDiagram={onDiagram}
                onClose={() => {
                  onReplay(null);
                }}
              />
            )}
            {selected ? (
              <FunctionPanel
                key={functionKey(selected.path, selected.qualname)}
                prId={prId}
                fn={selected}
                target={target}
                enabled={data.enabled}
                canTrace={data.languages[selected.language]?.can_trace ?? false}
                onChanged={panel.reload}
                onReplay={(runId) => {
                  onReplay({ runId, step: 0 });
                }}
              />
            ) : (
              <p className="muted">Pick a function.</p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

interface FunctionProps {
  prId: number;
  fn: ProbeFunction;
  target: ProbeTargetView | null;
  enabled: boolean;
  canTrace: boolean;
  onChanged: () => void;
  onReplay: (runId: number) => void;
}

function FunctionPanel({ prId, fn, target, enabled, canTrace, onChanged, onReplay }: FunctionProps) {
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const [words, setWords] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  // The function is kept on the server once you start probing it.
  const withTarget = (action: (t: ProbeTargetView) => Promise<unknown>): void => {
    setError(null);
    const ready = target ? Promise.resolve(target) : probeApi.addTarget(prId, fn.path, fn.qualname);
    setStarting(true);
    ready
      .then(action)
      .then(
        () => {
          setStarting(false);
          onChanged();
        },
        (err: unknown) => {
          setStarting(false);
          setError(errorMessage(err));
        },
      );
  };
  const callers = [...fn.callers, ...(target?.callers ?? [])];
  const probes = target?.probes ?? [];
  const defaultStubs = target?.stubs ?? [];

  const saveNew = (fields: ProbeFields): Promise<unknown> =>
    new Promise((resolve, reject) => {
      const ready = target ? Promise.resolve(target) : probeApi.addTarget(prId, fn.path, fn.qualname);
      ready
        .then((t) => probeApi.addProbe(t.id, fields))
        .then(
          (value) => {
            setEditing(null);
            onChanged();
            resolve(value);
          },
          reject,
        );
    });

  return (
    <section className="stack" aria-label={`Probe ${fn.qualname}`}>
      <div className="card card-pad stack">
        <div className="row wrap">
          <h2 className="mono probe-name">{fn.qualname}</h2>
          <span className="mono xs muted">
            {fn.path}:{fn.line}-{fn.end_line}
          </span>
        </div>
        <pre className="code-block">{fn.signature}</pre>
        {fn.doc && <p className="small sub">{fn.doc}</p>}
        {target?.notes && <p className="small">{target.notes}</p>}
        {callers.length > 0 && (
          <details>
            <summary className="row small">
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />
              Called from {callers.length} place{callers.length === 1 ? "" : "s"}
            </summary>
            <ul className="mono xs probe-callers">
              {callers.map((caller, index) => (
                <li key={index}>
                  {caller.repo ? `${caller.repo}: ` : ""}
                  {caller.path}:{caller.line} <span className="muted">{caller.text}</span>
                </li>
              ))}
            </ul>
          </details>
        )}
        <div className="row wrap">
          <button
            type="button"
            className="btn"
            disabled={starting || target?.suggest_state === "working"}
            onClick={() => {
              withTarget((t) => probeApi.suggest(t.id));
            }}
          >
            {target?.suggest_state === "working" ? "Suggesting…" : probes.some((p) => p.origin === "suggested") ? "Suggest again" : "Suggest cases and stubs"}
          </button>
          <span className="xs muted">The model reads the function and its callers and proposes calls worth trying.</span>
        </div>
        {target?.suggest_state === "failed" && <p className="error small">Suggestions failed: {target.suggest_error}</p>}
        <form
          className="row wrap probe-words"
          onSubmit={(e) => {
            e.preventDefault();
            const text = words.trim();
            if (!text) return;
            withTarget((t) =>
              probeApi.interpret(t.id, text).then(() => {
                setWords("");
              }),
            );
          }}
        >
          <input
            className="input grow"
            aria-label="Describe a call"
            placeholder="pass an empty list   ·   call it with 1 and 2, expect 3"
            value={words}
            onChange={(e) => {
              setWords(e.target.value);
            }}
          />
          <button type="submit" className="btn" disabled={!words.trim() || target?.typing}>
            {target?.typing ? "Reading…" : "Make a probe"}
          </button>
        </form>
        {target?.typed_error && <p className="error small">{target.typed_error}</p>}
        <details>
          <summary className="row small">
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />Stubs new probes start with ({defaultStubs.length})</summary>
          <DefaultStubs
            stubs={defaultStubs}
            language={fn.language}
            onSave={(stubs) =>
              new Promise((resolve, reject) => {
                const ready = target ? Promise.resolve(target) : probeApi.addTarget(prId, fn.path, fn.qualname);
                ready.then((t) => probeApi.setStubs(t.id, stubs)).then((value) => {
                  onChanged();
                  resolve(value);
                }, reject);
              })
            }
          />
        </details>
        {error && <p className="error small">{error}</p>}
      </div>

      <div className="row wrap">
        <h3 className="grow">Probes</h3>
        {probes.length > 1 && (
          <button
            type="button"
            className="btn btn-sm"
            disabled={!enabled}
            onClick={() => {
              withTarget((t) => probeApi.runAll(t.id));
            }}
          >
            Run all
          </button>
        )}
        <button
          type="button"
          className="btn btn-sm btn-primary"
          onClick={() => {
            setEditing("new");
          }}
        >
          New probe
        </button>
      </div>
      {editing === "new" && (
        <ProbeEditor
          defaultStubs={defaultStubs}
          qualname={fn.qualname}
          language={fn.language}
          canTrace={canTrace}
          onSave={saveNew}
          onCancel={() => {
            setEditing(null);
          }}
        />
      )}
      {probes.length === 0 && editing !== "new" && (
        <p className="muted small">No probes yet. Describe a call above, ask for suggestions, or make one yourself.</p>
      )}
      {probes.map((probe) =>
        editing === probe.id ? (
          <ProbeEditor
            key={probe.id}
            probe={probe}
            defaultStubs={defaultStubs}
            qualname={fn.qualname}
            language={fn.language}
            canTrace={canTrace}
            onSave={(fields) =>
              probeApi.updateProbe(probe.id, fields).then(() => {
                setEditing(null);
                onChanged();
              })
            }
            onCancel={() => {
              setEditing(null);
            }}
          />
        ) : (
          <ProbeCard
            key={probe.id}
            probe={probe}
            fn={fn}
            enabled={enabled}
            onEdit={() => {
              setEditing(probe.id);
            }}
            onChanged={onChanged}
            onReplay={onReplay}
          />
        ),
      )}
    </section>
  );
}

interface CardProps {
  probe: ProbeView;
  fn: ProbeFunction;
  enabled: boolean;
  onEdit: () => void;
  onChanged: () => void;
  onReplay: (runId: number) => void;
}

function ProbeCard({ probe, fn, enabled, onEdit, onChanged, onReplay }: CardProps) {
  const [error, setError] = useState<string | null>(null);
  const run = probe.last_run;
  const busy = run?.status === "queued" || run?.status === "running";
  const expected = expectText(probe.expect);
  const act = (action: Promise<unknown>): void => {
    setError(null);
    action.then(onChanged, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  const addStub = (stub: ProbeStub): void => {
    if (probe.stubs.some((s) => s.target === stub.target)) return;
    act(probeApi.updateProbe(probe.id, { stubs: [...probe.stubs, stub] }));
  };

  return (
    <article className="card card-pad stack probe-card" aria-label={probe.label || callText(fn.qualname, probe.args, probe.kwargs, fn.language)}>
      <div className="row wrap">
        {run && <VerdictTag run={run} />}
        <b>{probe.label || "Probe"}</b>
        <span className="tag">{ORIGIN_WORDS[probe.origin]}</span>
        <span className="push-end row">
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={!enabled || busy}
            title={enabled ? "Run it in the sandbox" : "Running code is off for this repository"}
            onClick={() => {
              act(probeApi.run(probe.id));
            }}
          >
            {run ? "Run again" : "Run"}
          </button>
          <button type="button" className="btn btn-sm" onClick={onEdit}>
            Change
          </button>
          <button
            type="button"
            className="btn btn-sm btn-quiet"
            disabled={busy}
            onClick={() => {
              act(probeApi.deleteProbe(probe.id));
            }}
          >
            Delete
          </button>
        </span>
      </div>
      <code className="mono small probe-call">{callText(fn.qualname, probe.args, probe.kwargs, fn.language, probe.receiver)}</code>
      {probe.note && probe.origin !== "typed" && <span className="xs muted">{probe.note}</span>}
      <div className="row wrap xs">
        {expected ? <span>Expect: {expected}</span> : <span className="muted">No expectation: it shows what happens.</span>}
        {probe.stubs.length > 0 && (
          <span className="muted" title={probe.stubs.map((s) => s.target).join("\n")}>
            · {probe.stubs.length} stub{probe.stubs.length === 1 ? "" : "s"}
          </span>
        )}
        {probe.trace && <span className="muted">· records steps</span>}
      </div>
      {run && <ProbeResult run={run} language={fn.language} stale={probe.stale} onStub={addStub} onReplay={onReplay} />}
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
    </article>
  );
}
