import { useState } from "react";

import { modelSourceApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { ModelSource } from "../types";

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
    <div className="model-source">
      <fieldset>
        <legend>Send model requests through</legend>
        <label>
          <input type="radio" name="model-source" checked={data.source === "api"} onChange={() => { choose("api"); }} /> An
          Anthropic API key{" "}
          <span className="muted small">
            {data.api_key_set ? "(set)" : "(not set: run uv run assay secrets setup)"} Billed per call to that key.
          </span>
        </label>
        <label>
          <input
            type="radio"
            name="model-source"
            checked={data.source === "claude_code"}
            onChange={() => {
              choose("claude_code");
            }}
          />{" "}
          My Claude Code{" "}
          <span className="muted small">
            {data.claude_code_found ? "(found)" : "(not found on PATH)"} Your installed Claude Code, signed in with your own
            Claude plan. Calls count against your plan's usage limits; costs shown are Claude Code's estimates.
          </span>
        </label>
      </fieldset>
      <div className="actions">
        <button type="button" onClick={test} disabled={testing}>
          {testing ? "Testing…" : "Test"}
        </button>
        {status && (
          <span className="small" role="status">
            {status}
          </span>
        )}
      </div>
      {results.length > 0 && (
        <ul className="small" aria-label="Models tested">
          {results.map((r) => (
            <li key={r.model}>
              <span className="mono">{r.model}</span>:{" "}
              {r.ok ? <span className="ok">working</span> : <span className="error">{r.error ?? "failed"}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
