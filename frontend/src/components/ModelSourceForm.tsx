import { useState } from "react";

import { modelSourceApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { ModelSource } from "../types";
import { Icon, type IconName } from "./Icon";

interface Choice {
  source: ModelSource["source"];
  icon: IconName;
  title: string;
  what: string;
  status: (data: ModelSource) => { ok: boolean; text: string };
}

const CHOICES: readonly Choice[] = [
  {
    source: "claude_code",
    icon: "monitor",
    title: "My Claude Code",
    what: "Your installed Claude Code, signed in with your own Claude plan. Calls count against your plan's usage limits; costs shown are Claude Code's estimates.",
    status: (data) =>
      data.claude_code_found ? { ok: true, text: "Found" } : { ok: false, text: "Not found on PATH" },
  },
  {
    source: "api",
    icon: "lock",
    title: "An Anthropic API key",
    what: "Billed per call to that key, at API prices.",
    status: (data) =>
      data.api_key_set
        ? { ok: true, text: "Key set" }
        : { ok: false, text: "Not set: add it under Credentials below" },
  },
];

/** Where model requests go: the user's Anthropic API key, or their own Claude Code. */
export function ModelSourceForm({ version }: { version: number }) {
  const current = useResource(() => modelSourceApi.get(), String(version));
  const [status, setStatus] = useState<string | null>(null);
  const [results, setResults] = useState<{ model: string; ok: boolean; error: string | null }[]>([]);
  const [testing, setTesting] = useState(false);
  if (current.error && !current.data) return <p className="error">{current.error}</p>;
  if (!current.data) return null;
  const data = current.data;

  const choose = (source: ModelSource["source"]): void => {
    setStatus(null);
    setResults([]);
    modelSourceApi.save(source).then(current.reload, (err: unknown) => {
      setStatus(errorMessage(err));
    });
  };
  const test = (): void => {
    setTesting(true);
    setStatus(null);
    setResults([]);
    modelSourceApi
      .test()
      .then(
        (result) => {
          setStatus(result.ok ? "Working with every model the app uses." : "Not working with every model:");
          setResults(result.models);
        },
        (err: unknown) => {
          setStatus(errorMessage(err));
        },
      )
      .finally(() => {
        setTesting(false);
      });
  };

  return (
    <div className="stack model-source">
      <fieldset className="choice-group">
        <legend className="small sub">Send model requests through</legend>
        {CHOICES.map((choice) => {
          const selected = data.source === choice.source;
          const state = choice.status(data);
          return (
            <label key={choice.source} className={`choice-card${selected ? " is-selected" : ""}`}>
              <input
                type="radio"
                name="model-source"
                className="choice-input"
                checked={selected}
                onChange={() => {
                  choose(choice.source);
                }}
              />
              <span className="choice-icon">
                <Icon name={choice.icon} />
              </span>
              <span className="stack choice-body">
                <span className="row wrap choice-head">
                  <b>{choice.title}</b>
                  <span className={`choice-status ${state.ok ? "is-ok" : "is-missing"}`}>
                    <Icon name={state.ok ? "check" : "info"} size="sm" />
                    {state.text}
                  </span>
                </span>
                <span className="small sub">{choice.what}</span>
              </span>
              <span className="choice-mark" aria-hidden="true">
                {selected && <Icon name="check" size="sm" />}
              </span>
            </label>
          );
        })}
      </fieldset>
      <div className="row wrap model-test">
        <button type="button" className="btn btn-sm" onClick={test} disabled={testing}>
          {testing ? "Testing…" : "Test"}
        </button>
        <span className="xs muted">A tiny call to each model the app uses.</span>
        {status && (
          <span className="small" role="status">
            {status}
          </span>
        )}
      </div>
      {results.length > 0 && (
        <ul className="stack model-results" aria-label="Models tested">
          {results.map((r) => (
            <li key={r.model} className={`row small ${r.ok ? "state-ok" : "state-error"}`}>
              <Icon name={r.ok ? "check" : "x-circle"} size="sm" />
              <span className="mono">{r.model}</span>: {r.ok ? "working" : (r.error ?? "failed")}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
