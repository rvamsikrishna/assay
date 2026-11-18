import { useState } from "react";

import { contextApi } from "../api";
import { NotesEditor } from "../components/NotesEditor";
import { errorMessage } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";

export function Settings({ version }: { version: number }) {
  const notes = useResource(() => contextApi.workspaceNotes(), String(version));
  const repos = useResource(() => contextApi.repos(), String(version));

  return (
    <main className="page settings">
      <section>
        <h2>Workspace notes</h2>
        <p className="muted small">
          Facts and business rules the code does not state. Every review and chat, in every repository, reads them.
        </p>
        {notes.error && <p className="error">{notes.error}</p>}
        <NotesEditor notes={notes.data ?? []} repoId={null} onChanged={notes.reload} />
      </section>
      <section>
        <h2>Repositories</h2>
        {repos.data?.length === 0 && <p className="muted">Repositories appear here once you add a PR from them.</p>}
        <ul className="repo-list">
          {(repos.data ?? []).map((repo) => (
            <li key={repo.id}>
              <a
                href={`/repos/${repo.id}`}
                onClick={(e) => {
                  e.preventDefault();
                  navigate(`/repos/${repo.id}`);
                }}
              >
                {repo.full_name}
              </a>{" "}
              <span className="muted small">
                {repo.pr_count} PR{repo.pr_count === 1 ? "" : "s"} · {repo.note_count} note{repo.note_count === 1 ? "" : "s"}
                {repo.has_instructions ? " · has instructions" : ""}
              </span>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}

export function RepoSettings({ repoId, version }: { repoId: number; version: number }) {
  const repo = useResource(() => contextApi.repo(repoId), `${repoId}:${version}`);
  const [draft, setDraft] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  if (repo.error && !repo.data) return <main className="page"><p className="error">{repo.error}</p></main>;
  if (!repo.data) return <main className="page"><p className="muted">Loading…</p></main>;
  const data = repo.data;
  const instructions = draft ?? data.instructions;

  const save = (): void => {
    setStatus(null);
    contextApi.setInstructions(repoId, instructions).then(
      () => {
        setDraft(null);
        setStatus("Saved. The next analysis uses it.");
        repo.reload();
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <main className="page settings">
      <nav className="crumbs">
        <a
          href="/settings"
          onClick={(e) => {
            e.preventDefault();
            navigate("/settings");
          }}
        >
          ← Settings
        </a>
      </nav>
      <h2>{data.full_name}</h2>
      <section>
        <h3>Review instructions</h3>
        <p className="muted small">
          How you want this repository reviewed, e.g. “Flag any raw SQL. Public API changes need a changelog entry.”
          Reviews, explanations, drafts and chat follow them.
        </p>
        <textarea
          aria-label="Review instructions"
          value={instructions}
          rows={6}
          onChange={(e) => {
            setDraft(e.target.value);
          }}
        />
        <div className="actions">
          <button type="button" className="primary" disabled={draft === null} onClick={save}>
            Save instructions
          </button>
          {status && <span className="small">{status}</span>}
        </div>
      </section>
      <section>
        <h3>Notes for this repository</h3>
        <NotesEditor notes={data.notes} repoId={repoId} onChanged={repo.reload} />
      </section>
      <p className="muted small">
        The project's own rules (CONTRIBUTING, CODEOWNERS, lint and editor configs) are read automatically from the
        branch each PR targets.
      </p>
    </main>
  );
}
