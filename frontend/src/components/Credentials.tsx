import { useState, type SubmitEvent } from "react";

import { secretsApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { SecretCheck, SecretKind } from "../types";
import { Icon } from "./Icon";

const LABEL: Record<SecretKind, string> = {
  "github-read": "Read-only token",
  "github-write": "Write token",
  anthropic: "Anthropic API key",
};

const HINT: Record<SecretKind, string> = {
  "github-read": "Used for everything except posting. Fine-grained, read-only (github_pat_…).",
  "github-write": "Used only when you press Post review. A second token: Pull requests read and write.",
  anthropic: "Only needed when model requests go through an Anthropic API key (sk-ant-…).",
};

/** A password field that clears itself once saved; the value never comes back from the server. */
function SecretInput({
  kind,
  owner,
  onSaved,
  onCancel,
}: {
  kind: SecretKind;
  owner: string | null;
  onSaved: (warnings: string[]) => void;
  onCancel?: (() => void) | undefined;
}) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = (e: SubmitEvent<HTMLFormElement>): void => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    secretsApi
      .save(kind, value, owner)
      .then(
        (result) => {
          setValue("");
          onSaved(result.warnings);
        },
        (err: unknown) => {
          setError(errorMessage(err));
        },
      )
      .finally(() => {
        setBusy(false);
      });
  };
  return (
    <form className="row wrap secret-input" onSubmit={save}>
      <input
        className="input input-sm mono"
        type="password"
        autoComplete="off"
        spellCheck={false}
        aria-label={`${LABEL[kind]}${owner ? ` for ${owner}` : ""}`}
        placeholder="Paste the value"
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
        }}
      />
      <button type="submit" className="btn btn-sm btn-primary" disabled={busy || !value.trim()}>
        Save
      </button>
      {onCancel && (
        <button type="button" className="btn btn-sm btn-quiet" onClick={onCancel}>
          Cancel
        </button>
      )}
      {error && <span className="error small">{error}</span>}
    </form>
  );
}

/** One stored secret: masked value, Test, Replace, Remove. */
function SecretRow({
  kind,
  owner,
  masked,
  onChanged,
}: {
  kind: SecretKind;
  owner: string | null;
  masked: string | null;
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [check, setCheck] = useState<SecretCheck | null>(null);
  const [testing, setTesting] = useState(false);
  const [notes, setNotes] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const test = (): void => {
    setTesting(true);
    setCheck(null);
    setError(null);
    secretsApi
      .check(kind, owner)
      .then(setCheck, (err: unknown) => {
        setError(errorMessage(err));
      })
      .finally(() => {
        setTesting(false);
      });
  };
  const remove = (): void => {
    setError(null);
    secretsApi.remove(kind, owner).then(
      () => {
        setConfirming(false);
        setCheck(null);
        onChanged();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };

  return (
    <div className="secret-row" data-testid={`secret-${kind}${owner ? `-${owner}` : ""}`}>
      <div className="stack secret-label">
        <b>{LABEL[kind]}</b>
        <span className="xs muted">{HINT[kind]}</span>
      </div>
      <div className="stack secret-value">
        {masked !== null && !editing ? (
          <div className="row wrap">
            <span className="row mono small secret-mask">
              <Icon name="lock" size="sm" />
              {masked}
            </span>
            <button type="button" className="btn btn-sm" onClick={test} disabled={testing}>
              {testing ? "Testing…" : "Test"}
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setEditing(true);
                setCheck(null);
              }}
            >
              Replace
            </button>
            {confirming ? (
              <span className="row small">
                Remove it from the credential store?
                <button type="button" className="btn btn-sm btn-danger" onClick={remove}>
                  Remove
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-quiet"
                  onClick={() => {
                    setConfirming(false);
                  }}
                >
                  Keep
                </button>
              </span>
            ) : (
              <button
                type="button"
                className="btn btn-sm btn-quiet"
                onClick={() => {
                  setConfirming(true);
                }}
              >
                Remove
              </button>
            )}
          </div>
        ) : (
          <div className="stack">
            {masked === null && <span className="small muted">Not set</span>}
            <SecretInput
              kind={kind}
              owner={owner}
              onSaved={(warnings) => {
                setEditing(false);
                setNotes(warnings);
                onChanged();
              }}
              onCancel={
                editing
                  ? () => {
                      setEditing(false);
                    }
                  : undefined
              }
            />
          </div>
        )}
        {notes.map((note) => (
          <span key={note} className="small state-warn">
            {note}
          </span>
        ))}
        {check && (
          <ul className="stack secret-check" aria-label={`Test of ${LABEL[kind]}`}>
            {check.results.map((r) => (
              <li key={r.name} className={`row small ${r.ok ? "state-ok" : "state-error"}`}>
                <Icon name={r.ok ? "check" : "x-circle"} size="sm" />
                {r.detail}
              </li>
            ))}
          </ul>
        )}
        {error && <span className="error small">{error}</span>}
      </div>
    </div>
  );
}

/** Adding the tokens for a GitHub user or organisation not in the list yet. */
function AddOwner({ onAdded }: { onAdded: () => void }) {
  const [owner, setOwner] = useState("");
  const [read, setRead] = useState("");
  const [write, setWrite] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const add = async (e: SubmitEvent<HTMLFormElement>): Promise<void> => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await secretsApi.save("github-read", read, owner.trim());
      if (write.trim()) await secretsApi.save("github-write", write, owner.trim());
      setOwner("");
      setRead("");
      setWrite("");
      onAdded();
    } catch (err: unknown) {
      setError(errorMessage(err));
      onAdded();
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      className="card card-pad stack add-owner"
      onSubmit={(e) => {
        void add(e);
      }}
    >
      <b>Add a GitHub user or organisation</b>
      <span className="xs muted">
        A fine-grained token covers one owner; create it with access to all of that owner&apos;s repositories so new ones
        need no update.
      </span>
      <div className="row wrap">
        <input
          className="input input-sm"
          aria-label="GitHub owner"
          placeholder="owner (user or org)"
          value={owner}
          onChange={(e) => {
            setOwner(e.target.value);
          }}
        />
        <input
          className="input input-sm mono"
          type="password"
          autoComplete="off"
          spellCheck={false}
          aria-label="Read-only token for the new owner"
          placeholder="read-only token"
          value={read}
          onChange={(e) => {
            setRead(e.target.value);
          }}
        />
        <input
          className="input input-sm mono"
          type="password"
          autoComplete="off"
          spellCheck={false}
          aria-label="Write token for the new owner"
          placeholder="write token (optional)"
          value={write}
          onChange={(e) => {
            setWrite(e.target.value);
          }}
        />
        <button type="submit" className="btn btn-sm btn-primary" disabled={busy || !owner.trim() || !read.trim()}>
          Add
        </button>
      </div>
      {error && <span className="error small">{error}</span>}
    </form>
  );
}

/** Settings > Credentials: what is in the OS credential store, set and checked here. */
export function Credentials({ version }: { version: number }) {
  const stored = useResource(() => secretsApi.list(), String(version));
  if (stored.error && !stored.data) return <p className="error">{stored.error}</p>;
  if (!stored.data) return null;
  const data = stored.data;
  return (
    <div className="stack credentials">
      <p className="small sub">
        Kept in <b>{data.store}</b>, never in the database or a file. Saved values are not shown again, only their last
        characters.
      </p>
      {data.github.length === 0 && <p className="small muted">No GitHub tokens yet.</p>}
      {data.github.map((entry) => (
        <div key={entry.owner} role="region" className="card stack secret-owner" aria-label={`GitHub tokens for ${entry.owner}`}>
          <h3 className="row mono">{entry.owner}</h3>
          <SecretRow kind="github-read" owner={entry.owner} masked={entry.read} onChanged={stored.reload} />
          <SecretRow kind="github-write" owner={entry.owner} masked={entry.write} onChanged={stored.reload} />
        </div>
      ))}
      <AddOwner onAdded={stored.reload} />
      <div role="region" className="card stack secret-owner" aria-label="Anthropic API key">
        <SecretRow kind="anthropic" owner={null} masked={data.anthropic} onChanged={stored.reload} />
      </div>
    </div>
  );
}
