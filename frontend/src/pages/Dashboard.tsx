import { useState } from "react";

import { api, updatesApi } from "../api";
import { RiskBadge, RunState, SeverityCounts, VerdictBadge } from "../components/Badges";
import { errorMessage } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import { updateLabel } from "../lib/updates";
import {
  DEFAULT_FILTERS,
  visiblePrs,
  type ListFilters,
  type SortKey,
  type StatusFilter,
  type VerdictFilter,
} from "../lib/prList";
import type { PrSummary } from "../types";

// Statuses you can set by hand; the posted ones are set by posting.
const SETTABLE = ["new", "analysed", "in_review", "ignored"] as const;

function StatusCell({ pr, onChanged }: { pr: PrSummary; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  if (!(SETTABLE as readonly string[]).includes(pr.my_status)) {
    return <span className="small">{pr.my_status.replace("_", " ")}</span>;
  }
  return (
    <>
      <select
        aria-label={`Your status for ${pr.repo}#${pr.number}`}
        value={pr.my_status}
        onChange={(e) => {
          api.setStatus(pr.id, e.target.value).then(onChanged, (err: unknown) => {
            setError(errorMessage(err));
          });
        }}
      >
        {SETTABLE.map((s) => (
          <option key={s} value={s}>
            {s.replace("_", " ")}
          </option>
        ))}
      </select>
      {error && <div className="error small">{error}</div>}
    </>
  );
}

const POLL_CHOICES = [0, 5, 15, 30, 60] as const;

function latestCheck(prs: PrSummary[]): string | null {
  const times = prs.map((pr) => pr.checked_at).filter((t): t is string => t !== null);
  return times.length > 0 ? times.reduce((a, b) => (Date.parse(a) > Date.parse(b) ? a : b)) : null;
}

/** "Check now", and how often the app checks open PRs for new commits by itself. */
function UpdateChecks({ prs, version }: { prs: PrSummary[]; version: number }) {
  const settings = useResource(() => updatesApi.get(), String(version));
  const [error, setError] = useState<string | null>(null);
  const [asked, setAsked] = useState(false);
  const last = latestCheck(prs);
  const minutes = settings.data?.poll_minutes;
  const choices: number[] = [...POLL_CHOICES];
  if (minutes !== undefined && !choices.includes(minutes)) choices.push(minutes);

  const checkNow = (): void => {
    setError(null);
    api.checkAll().then(
      () => {
        setAsked(true);
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };
  const save = (value: number): void => {
    setError(null);
    updatesApi.save({ poll_minutes: value }).then(settings.reload, (err: unknown) => {
      setError(errorMessage(err));
    });
  };

  return (
    <div className="update-checks small">
      <button type="button" onClick={checkNow}>
        Check for new commits
      </button>
      <label>
        Check automatically{" "}
        <select
          aria-label="Check for new commits automatically"
          value={minutes ?? ""}
          disabled={minutes === undefined}
          onChange={(e) => {
            save(Number(e.target.value));
          }}
        >
          {choices.map((m) => (
            <option key={m} value={m}>
              {m === 0 ? "never" : `every ${m} min`}
            </option>
          ))}
        </select>
      </label>
      <span className="muted">
        {asked ? "Checking… " : ""}
        {last ? `Last checked ${new Date(last).toLocaleTimeString()}` : "Not checked yet"}
      </span>
      {error && <span className="error">{error}</span>}
    </div>
  );
}

export function Dashboard({ version }: { version: number }) {
  const prs = useResource(() => api.listPrs(), String(version));
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [filters, setFilters] = useState<ListFilters>(DEFAULT_FILTERS);
  const [sort, setSort] = useState<SortKey>("risk");

  const add = async (): Promise<void> => {
    const urls = text
      .split(/\s+/)
      .map((u) => u.trim())
      .filter(Boolean);
    if (urls.length === 0) return;
    setBusy(true);
    setErrors([]);
    try {
      const result = await api.addPrs(urls);
      setErrors(result.errors.map((e) => `${e.url}: ${e.error}`));
      if (result.errors.length === 0) setText("");
      prs.reload();
    } catch (err: unknown) {
      setErrors([errorMessage(err)]);
    } finally {
      setBusy(false);
    }
  };

  const retry = (pr: PrSummary): void => {
    api.analyse(pr.id).then(prs.reload, (err: unknown) => {
      setErrors([errorMessage(err)]);
    });
  };

  const update = (change: Partial<ListFilters>): void => {
    setFilters({ ...filters, ...change });
  };
  const all = prs.data ?? [];
  const rows = visiblePrs(all, filters, sort);
  const sortHeader = (key: SortKey, label: string) => (
    <button
      type="button"
      className="sort-button"
      aria-pressed={sort === key}
      onClick={() => {
        setSort(key);
      }}
    >
      {label}
      {sort === key ? " ▾" : ""}
    </button>
  );

  return (
    <main className="page">
      <section className="add-prs">
        <h2>Add pull requests</h2>
        <textarea
          aria-label="Pull request URLs"
          placeholder="Paste one or more PR URLs (or owner/repo#123), separated by spaces or new lines"
          value={text}
          rows={3}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <div className="actions">
          <button type="button" className="primary" onClick={() => void add()} disabled={busy || !text.trim()}>
            Analyse
          </button>
        </div>
        {errors.length > 0 && (
          <ul className="error" role="alert">
            {errors.map((e) => (
              <li key={e}>{e}</li>
            ))}
          </ul>
        )}
      </section>

      <section>
        <div className="toolbar">
          <h2>Pull requests</h2>
          <div className="filters">
            <input
              type="search"
              aria-label="Filter"
              placeholder="Filter by title, repo or author"
              value={filters.text}
              onChange={(e) => {
                update({ text: e.target.value });
              }}
            />
            <select
              aria-label="Show"
              value={filters.status}
              onChange={(e) => {
                update({ status: e.target.value as StatusFilter });
              }}
            >
              <option value="todo">To review</option>
              <option value="done">Reviewed</option>
              <option value="ignored">Ignored</option>
              <option value="all">All</option>
            </select>
            <select
              aria-label="Verdict"
              value={filters.verdict}
              onChange={(e) => {
                update({ verdict: e.target.value as VerdictFilter });
              }}
            >
              <option value="all">Any verdict</option>
              <option value="needs_changes">Needs changes</option>
              <option value="careful_look">Needs a careful look</option>
              <option value="safe">Safe to approve</option>
              <option value="none">Not assessed</option>
            </select>
            <label>
              <input
                type="checkbox"
                checked={filters.openOnly}
                onChange={(e) => {
                  update({ openOnly: e.target.checked });
                }}
              />{" "}
              Open only
            </label>
          </div>
        </div>
        <UpdateChecks prs={all} version={version} />
        {prs.error && <p className="error">{prs.error}</p>}
        {prs.data && rows.length === 0 && (
          <p className="muted">{all.length === 0 ? "Nothing here yet." : `No pull requests match (${all.length} hidden by filters).`}</p>
        )}
        {rows.length > 0 && (
          <table className="pr-table">
            <thead>
              <tr>
                <th>{sortHeader("risk", "Risk")}</th>
                <th>{sortHeader("repo", "Pull request")}</th>
                <th>Author</th>
                <th>Status</th>
                <th>Verdict</th>
                <th>Findings</th>
                <th>Size</th>
                <th>{sortHeader("updated", "Yours")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((pr) => (
                <tr key={pr.id}>
                  <td>
                    <RiskBadge score={pr.risk_score} />
                  </td>
                  <td>
                    <a
                      href={`/prs/${pr.id}`}
                      onClick={(e) => {
                        e.preventDefault();
                        navigate(`/prs/${pr.id}`);
                      }}
                    >
                      <span className="mono">
                        {pr.repo}#{pr.number}
                      </span>{" "}
                      {pr.title || "(not fetched yet)"}
                    </a>
                    {pr.state !== "open" && <span className="badge">{pr.state}</span>}
                    {pr.intake_at && (
                      <span className="badge" title="Added automatically: your review was requested">
                        review requested
                      </span>
                    )}
                    {pr.update && (
                      <span
                        className="badge update-badge"
                        title={`${pr.update.file_count} file(s) in the PR change differently since the analysis`}
                      >
                        {updateLabel(pr.update)}
                      </span>
                    )}
                    {pr.check_error && (
                      <span className="badge warn" title={pr.check_error}>
                        check failed
                      </span>
                    )}
                    {pr.run?.status === "failed" && (
                      <div className="error small">
                        {pr.run.error}{" "}
                        <button
                          type="button"
                          className="link-button"
                          onClick={() => {
                            retry(pr);
                          }}
                        >
                          Retry
                        </button>
                      </div>
                    )}
                  </td>
                  <td>{pr.author}</td>
                  <td>
                    <RunState status={pr.run?.status} stage={pr.run?.stage} job={pr.job} queuePosition={pr.queue_position} />
                  </td>
                  <td>
                    <VerdictBadge verdict={pr.verdict} />
                  </td>
                  <td>
                    <SeverityCounts counts={pr.severity_counts} />
                  </td>
                  <td className="small">
                    <span className="add">+{pr.additions}</span> <span className="del">-{pr.deletions}</span>
                  </td>
                  <td>
                    <StatusCell pr={pr} onChanged={prs.reload} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </main>
  );
}
