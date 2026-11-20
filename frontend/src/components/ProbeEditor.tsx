import { useState } from "react";

import { errorMessage } from "../lib/format";
import { anyExpect, jsonText, parseAny, parseList, parseObject } from "../lib/probe";
import type { ProbeBehaviour, ProbeExpect, ProbeFields, ProbeStub, ProbeView } from "../types";

interface StubDraft {
  target: string;
  behaviour: ProbeBehaviour;
  value: string;
}

function toDraft(stub: ProbeStub): StubDraft {
  return { target: stub.target, behaviour: stub.behaviour, value: stub.behaviour === "fake" ? "" : jsonText(stub.value) };
}

/** The stubs as typed, or the first problem with them. */
function readStubs(drafts: StubDraft[]): { stubs: ProbeStub[] } | { error: string } {
  const stubs: ProbeStub[] = [];
  for (const [index, draft] of drafts.entries()) {
    const target = draft.target.trim();
    if (!target) {
      if (draft.value.trim()) return { error: `Stub ${index + 1} needs a target.` };
      continue;
    }
    if (draft.behaviour === "fake") {
      stubs.push({ target, behaviour: "fake", value: null });
      continue;
    }
    const value = parseAny(draft.value);
    if (!value.ok) return { error: `Stub ${target}: ${value.error}` };
    if (draft.behaviour === "raise" && (value.value === null || typeof value.value !== "object")) {
      return { error: `Stub ${target}: say which error, like {"type": "TimeoutError", "message": "slow"}.` };
    }
    stubs.push({ target, behaviour: draft.behaviour, value: value.value });
  }
  return { stubs };
}

const BEHAVIOUR_HINT: Record<ProbeBehaviour, string> = {
  fake: "Records every call and returns another fake. Good for whole SDKs.",
  return: "Returns this JSON value.",
  raise: 'Raises this error: {"type": "TimeoutError", "message": "slow"}.',
};

/** Rows of stubs: where to patch, how it behaves, and its value. */
export function StubsEditor({
  stubs,
  onChange,
  language,
}: {
  stubs: StubDraft[];
  onChange: (stubs: StubDraft[]) => void;
  language: string;
}) {
  const update = (index: number, change: Partial<StubDraft>): void => {
    onChange(stubs.map((stub, i) => (i === index ? { ...stub, ...change } : stub)));
  };
  const example = language === "python" ? "app.billing.send_notification or firebase_admin" : "src/notify.ts#send or firebase-admin";
  return (
    <div className="stack probe-stubs">
      {stubs.length === 0 && <p className="xs muted">No stubs: everything the function calls really runs.</p>}
      {stubs.map((stub, index) => (
        <div key={index} className="probe-stub-row">
          <input
            className="input input-sm mono"
            aria-label={`Stub ${index + 1} target`}
            placeholder={example}
            value={stub.target}
            onChange={(e) => {
              update(index, { target: e.target.value });
            }}
          />
          <select
            className="select select-sm"
            aria-label={`Stub ${index + 1} behaviour`}
            value={stub.behaviour}
            title={BEHAVIOUR_HINT[stub.behaviour]}
            onChange={(e) => {
              update(index, { behaviour: e.target.value as ProbeBehaviour });
            }}
          >
            <option value="fake">Fake it</option>
            <option value="return">Return</option>
            <option value="raise">Raise</option>
          </select>
          {stub.behaviour !== "fake" && (
            <input
              className="input input-sm mono"
              aria-label={`Stub ${index + 1} value`}
              placeholder={stub.behaviour === "raise" ? '{"type": "TimeoutError", "message": "slow"}' : '{"id": "msg-1"}'}
              value={stub.value}
              onChange={(e) => {
                update(index, { value: e.target.value });
              }}
            />
          )}
          <button
            type="button"
            className="btn btn-sm btn-quiet"
            aria-label={`Remove stub ${index + 1}`}
            onClick={() => {
              onChange(stubs.filter((_s, i) => i !== index));
            }}
          >
            Remove
          </button>
        </div>
      ))}
      <div>
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            onChange([...stubs, { target: "", behaviour: "fake", value: "" }]);
          }}
        >
          Add a stub
        </button>
      </div>
    </div>
  );
}

/** The stubs new probes of a function start with, edited and saved on their own. */
export function DefaultStubs({
  stubs,
  language,
  onSave,
}: {
  stubs: ProbeStub[];
  language: string;
  onSave: (stubs: ProbeStub[]) => Promise<unknown>;
}) {
  const [drafts, setDrafts] = useState<StubDraft[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const shown = drafts ?? stubs.map(toDraft);
  return (
    <div className="stack">
      <StubsEditor stubs={shown} onChange={setDrafts} language={language} />
      {drafts !== null && (
        <div className="row">
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => {
              const read = readStubs(drafts);
              if ("error" in read) {
                setError(read.error);
                return;
              }
              setError(null);
              onSave(read.stubs).then(
                () => {
                  setDrafts(null);
                },
                (err: unknown) => {
                  setError(errorMessage(err));
                },
              );
            }}
          >
            Save stubs
          </button>
          <button
            type="button"
            className="btn btn-sm btn-quiet"
            onClick={() => {
              setDrafts(null);
              setError(null);
            }}
          >
            Cancel
          </button>
        </div>
      )}
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

interface EditorProps {
  /** The probe to change; absent for a new one. */
  probe?: ProbeView;
  /** What a new probe starts with. */
  defaultStubs: ProbeStub[];
  qualname: string;
  language: string;
  canTrace: boolean;
  onSave: (fields: ProbeFields) => Promise<unknown>;
  onCancel: () => void;
}

/** Arguments, stubs and what should happen, for a new probe or one you change. */
export function ProbeEditor({ probe, defaultStubs, qualname, language, canTrace, onSave, onCancel }: EditorProps) {
  const expect: ProbeExpect = probe?.expect ?? anyExpect();
  const [label, setLabel] = useState(probe?.label ?? "");
  const [args, setArgs] = useState(probe ? jsonText(probe.args) : "[]");
  const [kwargs, setKwargs] = useState(probe && Object.keys(probe.kwargs).length > 0 ? jsonText(probe.kwargs) : "");
  const [receiver, setReceiver] = useState(probe?.receiver?.$expr ?? "");
  const [stubs, setStubs] = useState<StubDraft[]>((probe?.stubs ?? defaultStubs).map(toDraft));
  const [kind, setKind] = useState<ProbeExpect["kind"]>(expect.kind);
  const [value, setValue] = useState(expect.kind === "returns" ? jsonText(expect.value) : "");
  const [errorType, setErrorType] = useState(expect.type ?? "");
  const [calls, setCalls] = useState(expect.calls.map((c) => ({ stub: c.stub, times: String(c.times) })));
  const [trace, setTrace] = useState(probe?.trace ?? canTrace);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const isMethod = qualname.includes(".");

  /** The fields as typed, or the first problem with them. */
  const read = (): ProbeFields | string => {
    const parsedArgs = parseList(args);
    if (!parsedArgs.ok) return parsedArgs.error;
    const parsedKwargs = parseObject(kwargs);
    if (!parsedKwargs.ok) return parsedKwargs.error;
    const readStubsResult = readStubs(stubs);
    if ("error" in readStubsResult) return readStubsResult.error;
    const expected: ProbeExpect = { kind, calls: [] };
    if (kind === "returns") {
      const parsedValue = parseAny(value);
      if (!parsedValue.ok) return `Expected value: ${parsedValue.error}`;
      expected.value = parsedValue.value;
    }
    if (kind === "raises") {
      if (!errorType.trim()) return "Say which error you expect, like KeyError.";
      expected.type = errorType.trim();
    }
    for (const call of calls) {
      if (!call.stub.trim()) continue;
      const times = Number(call.times);
      if (!Number.isInteger(times) || times < 0) return `How many calls to ${call.stub}? A whole number from 0.`;
      expected.calls.push({ stub: call.stub.trim(), times });
    }
    const fields: ProbeFields = {
      label: label.trim(),
      args: parsedArgs.value,
      kwargs: parsedKwargs.value,
      stubs: readStubsResult.stubs,
      expect: expected,
      trace,
    };
    if (isMethod && receiver.trim()) fields.receiver = { $expr: receiver.trim() };
    else if (probe?.receiver) fields.clear_receiver = true;
    return fields;
  };

  const save = (): void => {
    const fields = read();
    if (typeof fields === "string") {
      setError(fields);
      return;
    }
    setError(null);
    setSaving(true);
    onSave(fields).then(
      () => {
        setSaving(false);
      },
      (err: unknown) => {
        setSaving(false);
        setError(errorMessage(err));
      },
    );
  };

  const exprHint =
    language === "python"
      ? 'Values are JSON. For anything else write {"$expr": "date(2024, 1, 31)"}: Python, run in the sandbox.'
      : 'Values are JSON. For anything else write {"$expr": "new Date(0)"}: JavaScript, run in the sandbox.';

  return (
    <form
      className="card card-pad stack probe-editor"
      aria-label={probe ? "Change the probe" : "New probe"}
      onSubmit={(e) => {
        e.preventDefault();
        save();
      }}
    >
      <label className="field">
        <span className="label">Name</span>
        <input className="input" aria-label="Probe name" value={label} placeholder="empty list" onChange={(e) => { setLabel(e.target.value); }} />
      </label>
      <label className="field">
        <span className="label">Arguments</span>
        <textarea className="textarea mono" aria-label="Arguments" rows={2} value={args} onChange={(e) => { setArgs(e.target.value); }} />
        <span className="xs muted">A JSON list, like [[0, 2], [0, 4]]. {exprHint}</span>
      </label>
      <label className="field">
        <span className="label">Named arguments</span>
        <input className="input mono" aria-label="Named arguments" value={kwargs} placeholder='{"limit": 5}' onChange={(e) => { setKwargs(e.target.value); }} />
      </label>
      {isMethod && (
        <label className="field">
          <span className="label">Instance</span>
          <input
            className="input mono"
            aria-label="Instance"
            value={receiver}
            placeholder={language === "python" ? `${qualname.split(".")[0] ?? ""}(scale=2)` : `new ${qualname.split(".")[0] ?? ""}(2)`}
            onChange={(e) => {
              setReceiver(e.target.value);
            }}
          />
          <span className="xs muted">An expression that builds the object to call the method on. Empty: built with no arguments.</span>
        </label>
      )}
      <fieldset className="stack">
        <legend className="label">Stubs</legend>
        <StubsEditor stubs={stubs} onChange={setStubs} language={language} />
      </fieldset>
      <fieldset className="stack">
        <legend className="label">What should happen</legend>
        <div className="row wrap">
          <select className="select select-sm" aria-label="Expected outcome" value={kind} onChange={(e) => { setKind(e.target.value as ProbeExpect["kind"]); }}>
            <option value="any">Anything: just look</option>
            <option value="returns">Returns</option>
            <option value="raises">Raises</option>
          </select>
          {kind === "returns" && (
            <input className="input input-sm mono" aria-label="Expected value" placeholder="3.0" value={value} onChange={(e) => { setValue(e.target.value); }} />
          )}
          {kind === "raises" && (
            <input className="input input-sm mono" aria-label="Expected error" placeholder="ZeroDivisionError" value={errorType} onChange={(e) => { setErrorType(e.target.value); }} />
          )}
        </div>
        {calls.map((call, index) => (
          <div key={index} className="row wrap">
            <input
              className="input input-sm mono"
              aria-label={`Expected call ${index + 1}`}
              placeholder="app.billing.send_notification"
              value={call.stub}
              onChange={(e) => {
                setCalls(calls.map((c, i) => (i === index ? { ...c, stub: e.target.value } : c)));
              }}
            />
            <span className="small">called</span>
            <input
              className="input input-sm"
              type="number"
              min="0"
              aria-label={`Times called ${index + 1}`}
              value={call.times}
              onChange={(e) => {
                setCalls(calls.map((c, i) => (i === index ? { ...c, times: e.target.value } : c)));
              }}
            />
            <span className="small">times</span>
            <button
              type="button"
              className="btn btn-sm btn-quiet"
              onClick={() => {
                setCalls(calls.filter((_c, i) => i !== index));
              }}
            >
              Remove
            </button>
          </div>
        ))}
        <div>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setCalls([...calls, { stub: stubs[0]?.target ?? "", times: "1" }]);
            }}
          >
            Expect a call
          </button>
        </div>
      </fieldset>
      {canTrace && (
        <label className="check">
          <input type="checkbox" checked={trace} onChange={(e) => { setTrace(e.target.checked); }} />
          Record each step, to replay the run
        </label>
      )}
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
      <div className="row">
        <button type="submit" className="btn btn-primary" disabled={saving}>
          {probe ? "Save" : "Add probe"}
        </button>
        <button type="button" className="btn btn-quiet" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
