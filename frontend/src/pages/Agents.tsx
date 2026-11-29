import { useState } from "react";

import { agentsApi } from "../api";
import { modelNote, withOwnModel } from "../lib/agentModels";
import { errorMessage, locationLabel, percent } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import { lineDiff } from "../lib/lineDiff";
import type {
  AgentStats,
  DismissReason,
  AgentChanges,
  AgentDetail,
  AgentList,
  AgentSummary,
  Trial,
  TrialItem,
} from "../types";

function Back() {
  return (
    <nav className="crumbs">
      <a
        href="/agents"
        onClick={(e) => {
          e.preventDefault();
          navigate("/agents");
        }}
      >
        ← Agents
      </a>
    </nav>
  );
}

function headingNames(slugs: string[], categories: Record<string, string>): string {
  return slugs.map((slug) => categories[slug] ?? slug).join(", ");
}

export function Agents({ version }: { version: number }) {
  const list = useResource(() => agentsApi.list(), String(version));
  const data = list.data;

  return (
    <main className="page agents-page">
      <h2>Agents</h2>
      <p className="muted small">
        Each agent reviews a PR with its own focus. Security and correctness run on every PR; rules and triage choose the
        others. Editing a prompt saves a new version, and findings record the version that produced them.
      </p>
      {list.error && <p className="error">{list.error}</p>}
      {data && <OwnModels list={data} onCleared={list.reload} />}
      {data && (
        <table className="agents-table">
          <thead>
            <tr>
              <th>Agent</th>
              <th>Reports under</th>
              <th>Runs when</th>
              <th>Prompt</th>
              <th>Results</th>
            </tr>
          </thead>
          <tbody>
            {data.agents.map((agent) => (
              <tr key={agent.slug} data-testid={`agent-row-${agent.slug}`} className={agent.enabled ? "" : "disabled"}>
                <td>
                  <a
                    href={`/agents/${agent.slug}`}
                    onClick={(e) => {
                      e.preventDefault();
                      navigate(`/agents/${agent.slug}`);
                    }}
                  >
                    {agent.name}
                  </a>
                  {!agent.built_in && <span className="badge">custom</span>}
                  {!agent.enabled && <span className="badge">disabled</span>}
                  {(agent.running_on ?? []).map((where) => (
                    <a
                      key={where.run_id}
                      className="running-now xs"
                      href={`/prs/${String(where.pr_id)}`}
                      title={where.title}
                      onClick={(e) => {
                        e.preventDefault();
                        navigate(`/prs/${String(where.pr_id)}`);
                      }}
                    >
                      <span className="status-chip status-running">Running now</span> {where.label}
                    </a>
                  ))}
                </td>
                <td className="small">{headingNames(agent.categories, data.categories)}</td>
                <td className="small">
                  {agent.required || agent.always_run ? "always" : [...agent.rules, "triage"].join("; ")}
                </td>
                <td className="small">
                  v{agent.version}
                  {agent.modified && <span className="badge">edited</span>}
                  {agent.model && <span className="muted"> · {agent.model}</span>}
                </td>
                <td className="small">
                  <StatsLine agent={agent} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="actions">
        <button
          type="button"
          onClick={() => {
            navigate("/agents/new");
          }}
        >
          New agent
        </button>
      </div>
    </main>
  );
}

/** Agents on a model of their own: each writes its own cached copy of the PR. */
function OwnModels({ list, onCleared }: { list: AgentList; onCleared: () => void }) {
  // The outcome sits outside the notice, so it stays the same element when the reloaded list
  // no longer needs the notice.
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const count = withOwnModel(list.agents, list.default_model);
  const clear = (): void => {
    setError(null);
    agentsApi
      .clearModels()
      .then((result) => {
        setDone(
          result.cleared === 1
            ? `1 agent now uses ${list.default_model}.`
            : `${String(result.cleared)} agents now use ${list.default_model}.`,
        );
        onCleared();
      })
      .catch((e: unknown) => {
        setError(errorMessage(e));
      });
  };
  return (
    <>
      {count > 0 && (
        <div className="notice notice-info" data-testid="own-models">
          <p>
            {count === 1 ? "One agent has a model of its own." : `${String(count)} agents have a model of their own.`} An agent asked on its own
            with another model than {list.default_model} cannot reuse the PR the other reviewers cached, so each review sends
            it again, and a dearer model costs more for every token.
          </p>
          <button type="button" onClick={clear}>
            Use {list.default_model} for all agents
          </button>
          {error && <p className="error">{error}</p>}
        </div>
      )}
      {done && <p className="muted small">{done}</p>}
    </>
  );
}

const PR_AGENT = "pr-agent";

function PrAgentStatus({ status }: { status: AgentList["pr_agent"] }) {
  if (status.installed === null) {
    return (
      <p className="warn small" data-testid="pr-agent-status">
        PR-Agent is not installed, so this agent fails when it runs. Install it with{" "}
        <code>uv run assay pr-agent install</code>, then enable the agent below.
      </p>
    );
  }
  const other = status.installed !== "custom" && status.installed !== status.expected;
  return (
    <p className="muted small" data-testid="pr-agent-status">
      PR-Agent {status.installed} is installed
      {other && ` (the app expects ${status.expected})`}. It reviews the same masked diff as the other agents, without
      access to GitHub, and costs one extra model call per PR without the shared cache.
    </p>
  );
}

function missTotal(agent: AgentSummary): number {
  return Object.values(agent.misses).reduce((sum, n) => sum + n, 0);
}

const REASON_LABELS: Record<DismissReason, string> = {
  wrong: "wrong",
  not_worth_raising: "not worth raising",
  duplicate: "duplicate",
  style: "style",
};

function dismissReasons(counts: AgentStats["dismissed_because"]): string {
  const parts = (Object.keys(REASON_LABELS) as DismissReason[])
    .filter((reason) => (counts[reason] ?? 0) > 0)
    .map((reason) => `${String(counts[reason])} ${REASON_LABELS[reason]}`);
  return parts.length > 0 ? ` (${parts.join(", ")})` : "";
}

function StatsLine({ agent }: { agent: AgentSummary }) {
  const s = agent.stats;
  const misses = missTotal(agent);
  if (s.raised === 0 && misses === 0) return <span className="muted">no findings yet</span>;
  return (
    <span>
      {s.raised} raised · {percent(s.accept_rate)} kept · {s.dismissed} dismissed · {s.rejected} rejected
      {s.address_rate !== null && <> · {percent(s.address_rate)} addressed</>}
      {misses > 0 && <> · {misses} missed</>}
    </span>
  );
}

function StatsSection({ agent, categories }: { agent: AgentDetail; categories: Record<string, string> }) {
  const s = agent.stats;
  return (
    <section>
      <h3>Results</h3>
      <p className="muted small">
        Over each PR&apos;s latest assessment. Kept means drafted into a review rather than dismissed; rejected means the
        verifier refuted it. Addressed means the lines a posted comment was on changed afterwards, or its thread was
        resolved; both signals are rough. Misses are comments you wrote by hand under this agent&apos;s headings on lines no finding
        covered.
      </p>
      <dl className="stats" data-testid="agent-stats">
        <dt>Raised</dt>
        <dd>{s.raised}</dd>
        <dt>Kept</dt>
        <dd>
          {s.drafted} ({percent(s.accept_rate)}), {s.posted} posted
        </dd>
        <dt>Addressed after posting</dt>
        <dd data-testid="agent-addressed">
          {s.addressed} ({percent(s.address_rate)}){s.pushed_back > 0 && <>, {s.pushed_back} pushed back</>}
        </dd>
        <dt>Cost per addressed comment</dt>
        <dd>{s.cost_per_addressed === null ? "none addressed yet" : `$${s.cost_per_addressed.toFixed(3)}`}</dd>
        <dt>Dismissed</dt>
        <dd>
          {s.dismissed}
          {dismissReasons(s.dismissed_because)}
        </dd>
        <dt>Rejected by verification</dt>
        <dd>{s.rejected}</dd>
        <dt>Missed</dt>
        <dd>
          {missTotal(agent) === 0
            ? "none recorded"
            : Object.entries(agent.misses)
                .map(([slug, n]) => `${n} under ${categories[slug] ?? slug}`)
                .join(", ")}
        </dd>
      </dl>
    </section>
  );
}

function Headings({
  categories,
  selected,
  onChange,
}: {
  categories: Record<string, string>;
  selected: string[];
  onChange: (slugs: string[]) => void;
}) {
  return (
    <div className="checkbox-list">
      {Object.entries(categories).map(([slug, label]) => (
        <label key={slug}>
          <input
            type="checkbox"
            checked={selected.includes(slug)}
            onChange={(e) => {
              onChange(e.target.checked ? [...selected, slug] : selected.filter((s) => s !== slug));
            }}
          />{" "}
          {label}
        </label>
      ))}
    </div>
  );
}

function PromptCompare({ before, after }: { before: string; after: string }) {
  return (
    <pre className="code prompt-diff" data-testid="prompt-diff">
      {lineDiff(before, after).map((line, index) => (
        <div key={index} className={`pd-${line.kind}`}>
          {line.kind === "added" ? "+ " : line.kind === "removed" ? "- " : "  "}
          {line.text}
        </div>
      ))}
    </pre>
  );
}

function SettingsForm({
  agent,
  list,
  onSaved,
}: {
  agent: AgentDetail;
  list: AgentList;
  onSaved: (agent: AgentDetail) => void;
}) {
  const [changes, setChanges] = useState<AgentChanges>({});
  const [status, setStatus] = useState<string | null>(null);
  const value = { ...agent, ...changes };
  const pathRules = changes.path_rules ?? agent.path_rules;
  const model = changes.model ?? agent.model ?? "";
  const set = (next: AgentChanges): void => {
    setChanges({ ...changes, ...next });
    setStatus(null);
  };

  const save = (): void => {
    agentsApi.update(agent.slug, changes).then(
      (saved) => {
        setChanges({});
        setStatus("Saved. The next analysis uses it.");
        onSaved(saved);
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <section>
      <h3>Settings</h3>
      <div className="form-grid">
        <label>
          Name
          <input
            aria-label="Name"
            value={value.name}
            onChange={(e) => {
              set({ name: e.target.value });
            }}
          />
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={value.enabled}
            disabled={agent.required}
            onChange={(e) => {
              set({ enabled: e.target.checked });
            }}
          />{" "}
          Enabled{agent.required && <span className="muted small"> (always runs; cannot be disabled)</span>}
        </label>
        <label>
          When relevant <span className="muted small">(what triage reads to decide whether to run it)</span>
          <textarea
            aria-label="When relevant"
            rows={2}
            value={value.when_relevant}
            onChange={(e) => {
              set({ when_relevant: e.target.value });
            }}
          />
        </label>
        <label>
          Model
          <select
            aria-label="Model"
            value={model}
            onChange={(e) => {
              set({ model: e.target.value });
            }}
          >
            <option value="">Default ({list.default_model})</option>
            {list.models.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
          {modelNote(agent, model || null, list) && (
            <span className="muted small" data-testid="model-note">
              {modelNote(agent, model || null, list)}
            </span>
          )}
        </label>
      </div>
      {agent.built_in ? (
        <p className="small">
          Reports under {headingNames(agent.categories, list.categories)}.{" "}
          {agent.rules.length > 0 && <>Forced on when {agent.rules.join(", or ")}. </>}
          {agent.extra_context.includes("database_schema") && "Also reads the schema file or recent migrations."}
        </p>
      ) : (
        <>
          <h4>Reports under</h4>
          <Headings
            categories={list.categories}
            selected={value.categories}
            onChange={(categories) => {
              set({ categories });
            }}
          />
          <label>
            Path rules <span className="muted small">(one regular expression per line; a match forces the agent on)</span>
            <textarea
              aria-label="Path rules"
              rows={3}
              value={pathRules.join("\n")}
              onChange={(e) => {
                set({ path_rules: e.target.value.split("\n") });
              }}
            />
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={value.always_run}
              onChange={(e) => {
                set({ always_run: e.target.checked });
              }}
            />{" "}
            Run on every PR
          </label>
        </>
      )}
      <div className="actions">
        <button type="button" className="primary" disabled={Object.keys(changes).length === 0} onClick={save}>
          Save settings
        </button>
        {status && <span className="small">{status}</span>}
      </div>
    </section>
  );
}

function itemLabel(item: TrialItem): string {
  const where = item.anchored ? locationLabel(item.path, item.start_line, item.end_line) : `${item.path ?? "no file"} (unanchored)`;
  return `[${item.severity}] ${item.title} — ${where}`;
}

function TrialOutcome({ trial }: { trial: Trial }) {
  if (trial.status === "queued" || trial.status === "running") {
    return <p className="muted small">Running on {trial.pr}…</p>;
  }
  if (trial.status === "failed") return <p className="error small">The trial failed: {trial.error}</p>;
  const result = trial.result;
  const changed = result.changed ?? [];
  const appeared = result.appeared ?? [];
  const disappeared = result.disappeared ?? [];
  const unchanged = result.unchanged ?? [];
  return (
    <div className="trial-result" data-testid="trial-result">
      <p className="small">
        On {trial.pr}, compared with{" "}
        {result.baseline_ran ? `version ${String(result.baseline_version)} in its last assessment` : "nothing: the agent did not run in its last assessment"}
        . Cost ${trial.cost_usd.toFixed(3)}.
      </p>
      {appeared.length + disappeared.length + changed.length === 0 && (
        <p className="small">No difference: the same {unchanged.length} finding(s).</p>
      )}
      {appeared.length > 0 && (
        <>
          <h5>Appeared ({appeared.length})</h5>
          <ul>
            {appeared.map((item, n) => (
              <li key={n} className="trial-appeared">
                {itemLabel(item)}
              </li>
            ))}
          </ul>
        </>
      )}
      {disappeared.length > 0 && (
        <>
          <h5>Disappeared ({disappeared.length})</h5>
          <ul>
            {disappeared.map((item, n) => (
              <li key={n} className="trial-disappeared">
                {itemLabel(item)}
              </li>
            ))}
          </ul>
        </>
      )}
      {changed.length > 0 && (
        <>
          <h5>Changed ({changed.length})</h5>
          <ul>
            {changed.map((pair, n) => (
              <li key={n}>
                {itemLabel(pair.after)} <span className="muted">({pair.differences.join("; ")})</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {unchanged.length > 0 && <p className="muted small">Unchanged: {unchanged.length}</p>}
      {(result.dropped ?? 0) > 0 && <p className="muted small">{result.dropped} malformed finding(s) dropped.</p>}
    </div>
  );
}

function TrialPanel({ slug, text, version }: { slug: string; text: string; version: number }) {
  const trials = useResource(() => agentsApi.trials(slug), `${slug}:${version}`);
  const [prId, setPrId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const prs = trials.data?.prs ?? [];
  const chosen = prId ?? prs[0]?.id ?? null;
  const [latest, ...earlier] = trials.data?.trials ?? [];

  return (
    <section className="trial">
      <h4>Try on a past PR</h4>
      <p className="muted small">
        Runs this agent with the text in the editor, saved or not, on a PR already assessed, and shows which of its
        findings would appear, disappear or change. Nothing is saved or posted.
      </p>
      {prs.length === 0 ? (
        <p className="muted small">Analyse a PR first.</p>
      ) : (
        <div className="actions">
          <select
            aria-label="Past PR"
            value={chosen ?? ""}
            onChange={(e) => {
              setPrId(Number(e.target.value));
            }}
          >
            {prs.map((pr) => (
              <option key={pr.id} value={pr.id}>
                {pr.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            disabled={chosen === null || !text.trim()}
            onClick={() => {
              if (chosen === null) return;
              setError(null);
              agentsApi.startTrial(slug, chosen, text).then(trials.reload, (err: unknown) => {
                setError(errorMessage(err));
              });
            }}
          >
            Try this text
          </button>
          {error && <span className="error small">{error}</span>}
        </div>
      )}
      {latest && <TrialOutcome trial={latest} />}
      {earlier.length > 0 && (
        <details>
          <summary>Earlier trials ({earlier.length})</summary>
          {earlier.map((trial) => (
            <TrialOutcome key={trial.id} trial={trial} />
          ))}
        </details>
      )}
    </section>
  );
}

function PromptEditor({
  agent,
  version,
  onSaved,
}: {
  agent: AgentDetail;
  version: number;
  onSaved: (agent: AgentDetail) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [compare, setCompare] = useState(false);
  const [viewing, setViewing] = useState<number | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const text = draft ?? agent.prompt;
  const shown = agent.versions.find((v) => v.version === viewing);
  const isPrAgent = agent.slug === PR_AGENT;

  const done = (promise: Promise<AgentDetail>, message: string): void => {
    promise.then(
      (saved) => {
        setDraft(null);
        setStatus(message);
        onSaved(saved);
      },
      (err: unknown) => {
        setStatus(errorMessage(err));
      },
    );
  };

  return (
    <section>
      <h3>
        {isPrAgent ? "Extra instructions for PR-Agent" : "Prompt"}{" "}
        <span className="muted small">version {agent.version}</span>
      </h3>
      <p className="muted small">
        {isPrAgent
          ? "PR-Agent's own prompt is fixed inside PR-Agent; this text is added to it as its extra instructions."
          : "The agent's focus and rules. The output format and the PR itself are added by the app, so an edit cannot break parsing or anchors."}
      </p>
      <textarea
        aria-label="Prompt"
        className="prompt-editor"
        rows={18}
        value={text}
        onChange={(e) => {
          setDraft(e.target.value);
          setStatus(null);
        }}
      />
      <div className="actions">
        <button
          type="button"
          className="primary"
          disabled={draft === null || draft.trim() === agent.prompt.trim()}
          onClick={() => {
            done(agentsApi.savePrompt(agent.slug, text), "Saved as a new version.");
          }}
        >
          Save as new version
        </button>
        {draft !== null && (
          <button
            type="button"
            onClick={() => {
              setDraft(null);
              setStatus(null);
            }}
          >
            Discard changes
          </button>
        )}
        {agent.default_prompt !== null && (
          <>
            <button
              type="button"
              disabled={!agent.modified && draft === null}
              onClick={() => {
                done(agentsApi.reset(agent.slug), "Reset to the default prompt.");
              }}
            >
              Reset to default
            </button>
            <label>
              <input
                type="checkbox"
                checked={compare}
                onChange={(e) => {
                  setCompare(e.target.checked);
                }}
              />{" "}
              Compare with default
            </label>
          </>
        )}
        {status && <span className="small">{status}</span>}
      </div>
      {compare && agent.default_prompt !== null && <PromptCompare before={agent.default_prompt} after={text} />}
      <TrialPanel slug={agent.slug} text={text} version={version} />
      <h4>Versions</h4>
      <ul className="versions">
        {agent.versions.map((v) => (
          <li key={v.version}>
            <button
              type="button"
              className="link-button"
              aria-expanded={viewing === v.version}
              onClick={() => {
                setViewing(viewing === v.version ? null : v.version);
              }}
            >
              v{v.version}
            </button>{" "}
            <span className="muted small">
              {v.origin} · {new Date(v.created_at).toLocaleString()}
              {v.version === agent.version && " · current"}
            </span>
          </li>
        ))}
      </ul>
      {shown && (
        <div className="version-view">
          <PromptCompare before={shown.prompt} after={text} />
          <button
            type="button"
            onClick={() => {
              setDraft(shown.prompt);
              setViewing(null);
            }}
          >
            Load v{shown.version} into the editor
          </button>
        </div>
      )}
    </section>
  );
}

export function AgentPage({ slug, version }: { slug: string; version: number }) {
  const agent = useResource(() => agentsApi.get(slug), `${slug}:${version}`);
  const list = useResource(() => agentsApi.list(), String(version));
  const [error, setError] = useState<string | null>(null);

  if (agent.error && !agent.data) {
    return (
      <main className="page">
        <Back />
        <p className="error">{agent.error}</p>
      </main>
    );
  }
  if (!agent.data || !list.data) return <main className="page"><p className="muted">Loading…</p></main>;
  const data = agent.data;

  return (
    <main className="page agent-page">
      <Back />
      <h2>
        {data.name} {!data.built_in && <span className="badge">custom</span>}
      </h2>
      {data.slug === PR_AGENT && <PrAgentStatus status={list.data.pr_agent} />}
      <StatsSection agent={data} categories={list.data.categories} />
      <PromptEditor key={data.version} agent={data} version={version} onSaved={agent.reload} />
      <SettingsForm key={`${data.slug}:${data.version}`} agent={data} list={list.data} onSaved={agent.reload} />
      {!data.built_in && (
        <section>
          <button
            type="button"
            className="danger"
            onClick={() => {
              if (!window.confirm(`Delete ${data.name}? Past results keep its findings.`)) return;
              agentsApi.remove(data.slug).then(
                () => {
                  navigate("/agents");
                },
                (err: unknown) => {
                  setError(errorMessage(err));
                },
              );
            }}
          >
            Delete agent
          </button>
          {error && <span className="error small"> {error}</span>}
        </section>
      )}
    </main>
  );
}

export function NewAgentPage() {
  const list = useResource(() => agentsApi.list(), "new");
  const [name, setName] = useState("");
  const [whenRelevant, setWhenRelevant] = useState("");
  const [categories, setCategories] = useState<string[]>([]);
  const [prompt, setPrompt] = useState<string | null>(null);
  const [pathRules, setPathRules] = useState("");
  const [alwaysRun, setAlwaysRun] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!list.data) return <main className="page"><p className="muted">Loading…</p></main>;
  const text = prompt ?? list.data.template;

  const create = (): void => {
    setError(null);
    agentsApi
      .create({
        name,
        when_relevant: whenRelevant,
        categories,
        prompt: text,
        path_rules: pathRules.split("\n"),
        always_run: alwaysRun,
      })
      .then(
        (created) => {
          navigate(`/agents/${created.slug}`);
        },
        (err: unknown) => {
          setError(errorMessage(err));
        },
      );
  };

  return (
    <main className="page agent-page">
      <Back />
      <h2>New agent</h2>
      <div className="form-grid">
        <label>
          Name
          <input
            aria-label="Name"
            value={name}
            onChange={(e) => {
              setName(e.target.value);
            }}
          />
        </label>
        <label>
          When relevant <span className="muted small">(what triage reads to decide whether to run it)</span>
          <textarea
            aria-label="When relevant"
            rows={2}
            value={whenRelevant}
            onChange={(e) => {
              setWhenRelevant(e.target.value);
            }}
          />
        </label>
      </div>
      <h4>Reports under</h4>
      <Headings categories={list.data.categories} selected={categories} onChange={setCategories} />
      <label>
        Prompt
        <textarea
          aria-label="Prompt"
          className="prompt-editor"
          rows={14}
          value={text}
          onChange={(e) => {
            setPrompt(e.target.value);
          }}
        />
      </label>
      <label>
        Path rules <span className="muted small">(optional; one regular expression per line)</span>
        <textarea
          aria-label="Path rules"
          rows={3}
          value={pathRules}
          onChange={(e) => {
            setPathRules(e.target.value);
          }}
        />
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={alwaysRun}
          onChange={(e) => {
            setAlwaysRun(e.target.checked);
          }}
        />{" "}
        Run on every PR
      </label>
      <div className="actions">
        <button type="button" className="primary" disabled={!name.trim() || categories.length === 0} onClick={create}>
          Create agent
        </button>
        {error && <span className="error small">{error}</span>}
      </div>
    </main>
  );
}
