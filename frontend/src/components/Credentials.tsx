import { useState, type SubmitEvent } from "react";

import { secretsApi } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { GitHubCliLink, GitHubOwnerSecrets, SecretCheck, SecretKind } from "../types";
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

/** Where each GitHub role's credential comes from, by the backend's rule: a stored token wins. */
function sourceText(entry: GitHubOwnerSecrets, link: GitHubCliLink): string {
  const reading = entry.read !== null ? "Reads with the stored token." : "Reads through the GitHub CLI.";
  let posting = "Posting is off; tick below or add a write token.";
  if (entry.write !== null) posting = "Posts with the stored write token.";
  else if (link.post) posting = "Posts through the GitHub CLI.";
  return `${reading} ${posting}`;
}

/** An owner linked to a gh account: which account, what it is used for, Test, posting, Disconnect. */
function CliRow({ entry, link, onChanged }: { entry: GitHubOwnerSecrets; link: GitHubCliLink; onChanged: () => void }) {
  const owner = entry.owner;
  const [confirming, setConfirming] = useState(false);
  const [check, setCheck] = useState<SecretCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const postsThroughCli = entry.write === null && link.post;

  const run = (work: () => Promise<void>): void => {
    setBusy(true);
    setError(null);
    work()
      .catch((err: unknown) => {
        setError(errorMessage(err));
      })
      .finally(() => {
        setBusy(false);
      });
  };
  const test = (): void => {
    setCheck(null);
    setTesting(true);
    run(async () => {
      try {
        // Both roles use the same gh token, so each line says which role it checked.
        const label = (result: SecretCheck, role: string): SecretCheck["results"] =>
          result.results.map((r) => ({ ...r, detail: `${role}: ${r.detail}` }));
        const read = await secretsApi.check("github-read", owner);
        const write = postsThroughCli ? await secretsApi.check("github-write", owner) : null;
        setCheck({
          ok: read.ok && (write?.ok ?? true),
          results: [...label(read, "Reading"), ...(write ? label(write, "Posting") : [])],
        });
      } finally {
        setTesting(false);
      }
    });
  };
  const setPosting = (post: boolean): void => {
    run(async () => {
      await secretsApi.linkGithubCli(owner, link.account, post);
      setCheck(null);
      onChanged();
    });
  };
  const disconnect = (): void => {
    run(async () => {
      await secretsApi.unlinkGithubCli(owner);
      onChanged();
    });
  };

  return (
    <div className="secret-row" data-testid={`secret-github-cli-${owner}`}>
      <div className="stack secret-label">
        <b>GitHub CLI</b>
        <span className="xs muted">
          The token stays in gh; Assay asks gh for it when needed, so signing out of gh takes effect here too.
        </span>
      </div>
      <div className="stack secret-value">
        <div className="row wrap">
          <span className="row mono small secret-mask">
            <Icon name="lock" size="sm" />
            {link.account}
          </span>
          <button type="button" className="btn btn-sm" onClick={test} disabled={busy}>
            {testing ? "Testing…" : "Test"}
          </button>
          {confirming ? (
            <span className="row small">
              Stop using gh for {owner}?
              <button type="button" className="btn btn-sm btn-danger" onClick={disconnect} disabled={busy}>
                Disconnect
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
              Disconnect
            </button>
          )}
        </div>
        <span className="small">{sourceText(entry, link)}</span>
        {entry.write === null && (
          <label className="check">
            <input
              type="checkbox"
              checked={link.post}
              disabled={busy}
              onChange={(e) => {
                setPosting(e.target.checked);
              }}
            />
            Post reviews as {link.account}
          </label>
        )}
        {check && (
          <ul className="stack secret-check" aria-label={`Test of GitHub CLI for ${owner}`}>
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

/** One GitHub user or organisation: its gh link, and the tokens that apply. */
function OwnerCard({ entry, onChanged }: { entry: GitHubOwnerSecrets; onChanged: () => void }) {
  const link = entry.cli;
  return (
    <div role="region" className="card stack secret-owner" aria-label={`GitHub access for ${entry.owner}`}>
      <h3 className="row mono">{entry.owner}</h3>
      {link && <CliRow entry={entry} link={link} onChanged={onChanged} />}
      {/* With gh linked, a token row appears only when a stored token overrides gh for that role. */}
      {(!link || entry.read !== null) && (
        <SecretRow kind="github-read" owner={entry.owner} masked={entry.read} onChanged={onChanged} />
      )}
      {(!link || entry.write !== null) && (
        <SecretRow kind="github-write" owner={entry.owner} masked={entry.write} onChanged={onChanged} />
      )}
    </div>
  );
}

/** Adding owners through an account of the user's GitHub CLI: pick the account, tick owners. */
function ConnectGithubCli({ existing, onAdded }: { existing: string[]; onAdded: () => void }) {
  const [attempt, setAttempt] = useState(0);
  const status = useResource(() => secretsApi.githubCli(), String(attempt));
  const [account, setAccount] = useState("");
  const [owners, setOwners] = useState<string[] | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [post, setPost] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const pick = (login: string): void => {
    setAccount(login);
    setOwners(null);
    setChosen([]);
    setError(null);
    if (!login) return;
    secretsApi.githubCliOwners(login).then(
      (result) => {
        setOwners(result.owners);
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };
  const connect = async (): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      for (const owner of chosen) await secretsApi.linkGithubCli(owner, account, post);
      setChosen([]);
    } catch (err: unknown) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
      onAdded();
    }
  };
  const checkAgain = (
    <button
      type="button"
      className="btn btn-sm"
      onClick={() => {
        setAttempt((n) => n + 1);
      }}
    >
      Check again
    </button>
  );

  if (status.error) return <span className="error small">{status.error}</span>;
  if (!status.data || status.loading) return <span className="small muted">Asking gh…</span>;
  const gh = status.data;
  if (!gh.available) {
    return (
      <div className="stack">
        <span className="small state-warn">{gh.error}</span>
        <div className="row">{checkAgain}</div>
      </div>
    );
  }
  if (gh.accounts.length === 0) {
    return (
      <div className="stack">
        <span className="small">
          gh is not signed in to github.com. Run <code>gh auth login</code> in a terminal, then check again.
        </span>
        <div className="row">{checkAgain}</div>
      </div>
    );
  }
  const selected = gh.accounts.find((a) => a.login === account);
  const known = new Set(existing.map((o) => o.toLowerCase()));
  return (
    <div className="stack">
      <span className="xs muted">
        Uses the logins of your GitHub CLI{gh.version ? ` (gh ${gh.version})` : ""}. Assay asks for one named account,
        never gh&apos;s active one, so switching accounts in gh changes nothing here.
      </span>
      <div className="row wrap">
        <select
          className="input input-sm"
          aria-label="GitHub CLI account"
          value={account}
          onChange={(e) => {
            pick(e.target.value);
          }}
        >
          <option value="">Choose an account</option>
          {gh.accounts.map((a) => (
            <option key={a.login} value={a.login} disabled={!a.ok}>
              {a.login}
              {a.active ? " (gh's active account)" : ""}
              {a.ok ? "" : " (signed out; run gh auth login)"}
            </option>
          ))}
        </select>
      </div>
      {selected && !selected.scopes.includes("repo") && (
        <span className="small state-warn">
          This login has no repo scope, so private repositories cannot be read. Run{" "}
          <code>gh auth refresh --scopes repo</code>, then check again.
        </span>
      )}
      {account && owners === null && !error && <span className="small muted">Finding the account&apos;s owners…</span>}
      {owners && (
        <fieldset className="stack cli-owners">
          <legend className="small">Owners whose pull requests you review here</legend>
          <div className="checkbox-list">
            {owners.map((owner) => {
              const added = known.has(owner.toLowerCase());
              return (
                <label key={owner} className="check">
                  <input
                    type="checkbox"
                    disabled={added}
                    checked={added || chosen.includes(owner)}
                    onChange={(e) => {
                      setChosen((current) =>
                        e.target.checked ? [...current, owner] : current.filter((o) => o !== owner),
                      );
                    }}
                  />
                  <span className="mono">{owner}</span>
                  {added && <span className="xs muted">already added</span>}
                </label>
              );
            })}
          </div>
        </fieldset>
      )}
      {owners && (
        <div className="stack">
          <label className="check">
            <input
              type="checkbox"
              checked={post}
              onChange={(e) => {
                setPost(e.target.checked);
              }}
            />
            Post reviews as {account}
          </label>
          <span className="xs muted">
            A gh token can write, unlike a read-only token. Assay reads through a client that refuses writes, and posts
            only when you press Post review. Leave this off to keep posting on a separate write token.
          </span>
          <div className="row">
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy || chosen.length === 0}
              onClick={() => {
                void connect();
              }}
            >
              Connect
            </button>
          </div>
        </div>
      )}
      {error && <span className="error small">{error}</span>}
    </div>
  );
}

/** Adding the tokens for a GitHub user or organisation not in the list yet. */
function AddTokens({ onAdded }: { onAdded: () => void }) {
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
      className="stack"
      onSubmit={(e) => {
        void add(e);
      }}
    >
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

type AddMode = "cli" | "tokens";

/** A GitHub user or organisation not in the list yet: through gh, or with pasted tokens. */
function AddOwner({ existing, onAdded }: { existing: string[]; onAdded: () => void }) {
  const [mode, setMode] = useState<AddMode>("cli");
  const tab = (value: AddMode, label: string) => (
    <button
      type="button"
      role="tab"
      className="tab"
      aria-selected={mode === value}
      onClick={() => {
        setMode(value);
      }}
    >
      {label}
    </button>
  );
  return (
    <div className="card card-pad stack add-owner">
      <b>Add a GitHub user or organisation</b>
      <div role="tablist" aria-label="How to connect" className="tabs">
        {tab("cli", "Use GitHub CLI")}
        {tab("tokens", "Paste tokens")}
      </div>
      {mode === "cli" ? <ConnectGithubCli existing={existing} onAdded={onAdded} /> : <AddTokens onAdded={onAdded} />}
    </div>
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
        characters. GitHub CLI tokens stay in gh.
      </p>
      {data.github.length === 0 && <p className="small muted">No GitHub owners yet.</p>}
      {data.github.map((entry) => (
        <OwnerCard key={entry.owner} entry={entry} onChanged={stored.reload} />
      ))}
      <AddOwner existing={data.github.map((entry) => entry.owner)} onAdded={stored.reload} />
      <div role="region" className="card stack secret-owner" aria-label="Anthropic API key">
        <SecretRow kind="anthropic" owner={null} masked={data.anthropic} onChanged={stored.reload} />
      </div>
    </div>
  );
}
