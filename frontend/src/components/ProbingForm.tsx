import { useState } from "react";

import { probeApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";

/** Settings > Probing: where code runs, which repositories may run, and the installed plugins. */
export function ProbingForm({ version }: { version: number }) {
  const settings = useResource(() => probeApi.settings(), String(version));
  const [error, setError] = useState<string | null>(null);
  if (settings.error && !settings.data) return <p className="error">{settings.error}</p>;
  if (!settings.data) return <p className="muted">Loading…</p>;
  const data = settings.data;
  const backends = data.plugins.filter((p) => p.kind === "backend");
  const adapters = data.plugins.filter((p) => p.kind === "adapter");
  const act = (action: Promise<unknown>): void => {
    setError(null);
    action.then(settings.reload, (err: unknown) => {
      setError(errorMessage(err));
    });
  };

  return (
    <div className="stack probing-form">
      <p className="muted small">
        Probing calls a function from a PR in a sandbox: no network, a read-only copy of the code, no access to your files
        or secrets. Dependencies are installed once per lockfile, with network, into a cached image.
      </p>
      <div className="stack" role="radiogroup" aria-label="Sandbox">
        {backends.map((backend) => (
          <label key={backend.name} className="check">
            <input
              type="radio"
              name="probe-backend"
              checked={data.backend === backend.name}
              onChange={() => {
                act(probeApi.chooseBackend(backend.name));
              }}
            />
            <span>
              <b>{backend.label}</b>{" "}
              <span className={`small ${backend.ok ? "state-ok" : "state-error"}`}>{backend.detail}</span>
              {backend.isolated === false && <span className="small state-warn"> Not isolated: for tests only.</span>}
              <span className="xs muted">
                {" "}
                · {backend.source}, version {backend.version}
              </span>
            </span>
          </label>
        ))}
      </div>
      <div className="stack">
        <span className="label">Repositories allowed to run code</span>
        {data.repos.length === 0 && <p className="muted small">Repositories appear here once you add a PR from them.</p>}
        <ul className="stack probing-repos">
          {data.repos.map((repo) => (
            <li key={repo.id}>
              <label className="check">
                <input
                  type="checkbox"
                  checked={repo.enabled}
                  onChange={(e) => {
                    act(probeApi.setRepo(repo.id, e.target.checked));
                  }}
                />
                <span className="mono small">{repo.full_name}</span>
              </label>
            </li>
          ))}
        </ul>
      </div>
      <div className="stack">
        <span className="label">Languages</span>
        <ul className="small">
          {adapters.map((adapter) => (
            <li key={adapter.name}>
              {adapter.label} <span className="xs muted">({adapter.source}, version {adapter.version})</span>
            </li>
          ))}
        </ul>
        <p className="xs muted">
          More languages and sandboxes come as plugins: Python packages with an <span className="mono">assay.probe_adapters</span>{" "}
          or <span className="mono">assay.probe_backends</span> entry point. Check one with{" "}
          <span className="mono">uv run assay probe check</span>. A plugin runs inside Assay with your rights: install only ones
          you trust.
        </p>
      </div>
      {data.problems.length > 0 && (
        <div className="notice notice-warn stack">
          <b>Plugins that did not load</b>
          <ul className="small">
            {data.problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </div>
      )}
      {error && <p className="error small">{error}</p>}
    </div>
  );
}
