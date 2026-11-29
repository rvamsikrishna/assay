import { useEffect, useState, type ReactNode } from "react";

import { contextApi, relatedApi, spendingApi } from "../api";
import { Credentials } from "../components/Credentials";
import { IntakeForm } from "../components/IntakeForm";
import { ModelsForm, RepoModelsForm } from "../components/ModelsForm";
import { ModelSourceForm } from "../components/ModelSourceForm";
import { NotesEditor } from "../components/NotesEditor";
import { ProbingForm } from "../components/ProbingForm";
import { LevelChoice, SwitchChoice } from "../components/ReviewChoices";
import { ReviewDefaultsForm } from "../components/ReviewDefaultsForm";
import { ServiceLinkList } from "../components/Related";
import { ThemeSwitch } from "../components/ThemeSwitch";
import { errorMessage } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import { levelLabel, ownChoice } from "../lib/reviewDefaults";
import { parseSettingsTab, SETTINGS_TABS, settingsPath, type SettingsTab } from "../lib/settingsTabs";
import type { RepoSummary } from "../types";

function AddServiceLink({ onAdded }: { onAdded: () => void }) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [kind, setKind] = useState<"http" | "queue" | "library">("http");
  const [hint, setHint] = useState("");
  const [error, setError] = useState<string | null>(null);
  const ready = from.includes("/") && to.includes("/");
  return (
    <div className="add-link">
      <input aria-label="From repository" placeholder="owner/caller" value={from} onChange={(e) => { setFrom(e.target.value); }} />
      <span> → </span>
      <input aria-label="To repository" placeholder="owner/callee" value={to} onChange={(e) => { setTo(e.target.value); }} />
      <select aria-label="Kind" value={kind} onChange={(e) => { setKind(e.target.value as typeof kind); }}>
        <option value="http">HTTP</option>
        <option value="queue">queue</option>
        <option value="library">library</option>
      </select>
      <input aria-label="Via" placeholder="PAYMENTS_URL or topic name" value={hint} onChange={(e) => { setHint(e.target.value); }} />
      <button
        type="button"
        disabled={!ready}
        onClick={() => {
          setError(null);
          relatedApi.addServiceLink({ from_repo: from.trim(), to_repo: to.trim(), kind, hint }).then(
            () => {
              setFrom("");
              setTo("");
              setHint("");
              onAdded();
            },
            (err: unknown) => {
              setError(errorMessage(err));
            },
          );
        }}
      >
        Add link
      </button>
      {error && <span className="error small"> {error}</span>}
    </div>
  );
}

function SpendingForm({ version }: { version: number }) {
  const current = useResource(() => spendingApi.get(), String(version));
  const [draft, setDraft] = useState<{ cap: string; ask: string } | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  if (!current.data) return null;
  const values = draft ?? { cap: String(current.data.cap_usd), ask: String(current.data.ask_above_usd) };

  const save = (): void => {
    setStatus(null);
    spendingApi.save({ cap_usd: Number(values.cap), ask_above_usd: Number(values.ask) }).then(
      () => {
        setDraft(null);
        setStatus("Saved. New analyses use it.");
        current.reload();
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <div className="form-grid">
      <label>
        Cap per analysis (USD)
        <input
          aria-label="Cap per analysis"
          type="number"
          min="0.01"
          step="0.5"
          value={values.cap}
          onChange={(e) => {
            setDraft({ ...values, cap: e.target.value });
          }}
        />
        <span className="muted small">No new model call starts once an analysis has spent this much.</span>
      </label>
      <label>
        Ask first above (USD)
        <input
          aria-label="Ask first above"
          type="number"
          min="0"
          step="0.5"
          value={values.ask}
          onChange={(e) => {
            setDraft({ ...values, ask: e.target.value });
          }}
        />
        <span className="muted small">
          An analysis estimated to cost more waits for you to choose: everything, security and correctness only, or
          skip.
        </span>
      </label>
      <div className="actions">
        <button type="button" className="primary" disabled={draft === null} onClick={save}>
          Save spending limits
        </button>
        {status && <span className="small">{status}</span>}
      </div>
    </div>
  );
}

/** Follows the URL hash, so links such as /settings#reviews, Back and Forward pick the tab. */
function useSettingsTab(): [SettingsTab, (tab: SettingsTab) => void] {
  const [tab, setTab] = useState(() => parseSettingsTab(window.location.hash));
  useEffect(() => {
    const sync = (): void => {
      setTab(parseSettingsTab(window.location.hash));
    };
    window.addEventListener("hashchange", sync);
    window.addEventListener("popstate", sync);
    return () => {
      window.removeEventListener("hashchange", sync);
      window.removeEventListener("popstate", sync);
    };
  }, []);
  const choose = (next: SettingsTab): void => {
    setTab(next);
    // Replaced rather than pushed: switching tabs should not fill the Back button.
    window.history.replaceState(null, "", settingsPath(next));
  };
  return [tab, choose];
}

export function Settings({ version }: { version: number }) {
  const notes = useResource(() => contextApi.workspaceNotes(), String(version));
  const repos = useResource(() => contextApi.repos(), String(version));
  const links = useResource(() => relatedApi.serviceLinks(), String(version));
  const [tab, setTab] = useSettingsTab();

  // Every panel stays mounted and only the chosen one shows, so unsaved edits survive a tab switch.
  const panel = (key: SettingsTab, children: ReactNode) => (
    <div role="tabpanel" id={`settings-panel-${key}`} aria-labelledby={`settings-tab-${key}`} hidden={tab !== key}>
      {children}
    </div>
  );

  return (
    <main className="page settings">
      <h1>Settings</h1>
      <div className="tabs settings-tabs" role="tablist" aria-label="Settings sections">
        {SETTINGS_TABS.map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            id={`settings-tab-${key}`}
            className="tab"
            aria-selected={tab === key}
            aria-controls={`settings-panel-${key}`}
            onClick={() => {
              setTab(key);
            }}
          >
            {label}
          </button>
        ))}
      </div>
      {panel(
        "general",
        <>
          <section>
            <h2>Appearance</h2>
            <p className="muted small">System follows your operating system, switching live. Kept in this browser.</p>
            <ThemeSwitch showLabels />
          </section>
          <section>
            <h2>Spending</h2>
            <SpendingForm version={version} />
          </section>
        </>,
      )}
      {panel(
        "model",
        <section>
          <h2>Model</h2>
          <ModelSourceForm version={version} />
          <ModelsForm version={version} />
        </section>,
      )}
      {panel(
        "credentials",
        <section>
          <h2>Credentials</h2>
          <Credentials version={version} />
        </section>,
      )}
      {panel(
        "reviews",
        <>
          <section>
            <h2>Review defaults</h2>
            <ReviewDefaultsForm version={version} />
          </section>
          <section>
            <h2>Review requests</h2>
            <IntakeForm version={version} />
          </section>
          <section>
            <h2>Workspace notes</h2>
            <p className="muted small">
              Facts and business rules the code does not state. Every review and chat, in every repository, reads them.
            </p>
            {notes.error && <p className="error">{notes.error}</p>}
            <NotesEditor notes={notes.data ?? []} repoId={null} onChanged={notes.reload} />
          </section>
        </>,
      )}
      {panel(
        "repositories",
        <>
          <RepositoryList repos={repos.data} />
          <section>
            <h2>Service map</h2>
            <p className="muted small">
              Which repository another one reaches, and through what: a URL setting, a queue topic or a shared library.
              Chat reads across these links.
            </p>
            <ServiceLinkList links={links.data ?? []} onChanged={links.reload} />
            <AddServiceLink onAdded={links.reload} />
          </section>
        </>,
      )}
      {panel(
        "probing",
        <section>
          <h2>Probing</h2>
          <ProbingForm version={version} />
        </section>,
      )}
    </main>
  );
}

function RepositoryList({ repos }: { repos: RepoSummary[] | null }) {
  return (
    <section>
      <h2>Repositories</h2>
      {repos?.length === 0 && <p className="muted">Repositories appear here once you add a PR from them.</p>}
      <ul className="repo-list">
        {(repos ?? []).map((repo) => (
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
          href={settingsPath("repositories")}
          onClick={(e) => {
            e.preventDefault();
            navigate(settingsPath("repositories"));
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
          Reviews, explanations, drafts and chat follow them, after the instructions for every repository.
        </p>
        {data.defaults.instructions.trim() && (
          <div className="stack default-instructions">
            <span className="small sub">For every repository (Settings &gt; Reviews)</span>
            <p className="small">{data.defaults.instructions}</p>
          </div>
        )}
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
        <h3>Strictness</h3>
        <p className="muted small">
          What the assessment shows and the review drafts. Every agent still runs and the verdict is unchanged; hidden
          findings are one click away.
        </p>
        <LevelChoice
          label="Strictness"
          name="strictness"
          levels={data.strictness_levels}
          value={ownChoice(data.own.strictness)}
          defaultName={levelLabel(data.strictness_levels, data.defaults.strictness)}
          onChoose={(level) => {
            contextApi.setStrictness(repoId, level).then(repo.reload, (err: unknown) => {
              setStatus(errorMessage(err));
            });
          }}
        />
      </section>
      <section>
        <h3>Review effort</h3>
        <p className="muted small">
          How hard the reviewers look. Higher effort finds more on large PRs and costs more; the cost estimate counts
          it.
        </p>
        <LevelChoice
          label="Review effort"
          name="effort"
          levels={data.effort_levels}
          value={ownChoice(data.own.effort)}
          defaultName={levelLabel(data.effort_levels, data.defaults.effort)}
          onChoose={(level) => {
            contextApi.setEffort(repoId, level).then(repo.reload, (err: unknown) => {
              setStatus(errorMessage(err));
            });
          }}
        />
      </section>
      <section>
        <h3>Models</h3>
        <p className="muted small">
          The models reviews of this repository use, in place of Settings &gt; Model. An agent with a model of its own
          (Agents page) keeps it. Small tasks use the same model everywhere.
        </p>
        <RepoModelsForm repoId={repoId} version={version} />
      </section>
      <section>
        <h3>Language checklists</h3>
        <SwitchChoice
          label="Use language checklists"
          name="checklists"
          value={ownChoice(data.own.checklists)}
          defaultOn={data.defaults.checklists}
          onChoose={(choice) => {
            contextApi.setChecklists(repoId, choice).then(repo.reload, (err: unknown) => {
              setStatus(errorMessage(err));
            });
          }}
        />
        <p className="muted small">
          Reviewers get a short checklist for each kind of file in the PR, such as Python, SQL or TypeScript, to help
          them be precise. Rules in the repository's .opencodereview/rule.json apply either way.
        </p>
      </section>
      <section>
        <h3>Test files</h3>
        <SwitchChoice
          label="Review test and spec files"
          name="test-files"
          value={ownChoice(data.own.test_files)}
          defaultOn={data.defaults.test_files}
          onChoose={(choice) => {
            contextApi.setTestFiles(repoId, choice).then(repo.reload, (err: unknown) => {
              setStatus(errorMessage(err));
            });
          }}
        />
        <p className="muted small">
          Off by default to save tokens: test and spec files are listed with the PR's files, but their code is not sent
          to the reviewers. Applies from the next analysis.
        </p>
      </section>
      <section>
        <h3>Notes for this repository</h3>
        <NotesEditor notes={data.notes} repoId={repoId} onChanged={repo.reload} />
      </section>
      <p className="muted small">
        The project's own written rules (CONTRIBUTING, AGENTS.md, CLAUDE.md) are read automatically from the branch
        each PR targets.
      </p>
    </main>
  );
}
