import { useState, type MouseEvent } from "react";

import { api, updatesApi } from "../api";
import { RiskBadge, RunState, SeverityCounts, VerdictBadge } from "../components/Badges";
import { Icon, type IconName } from "../components/Icon";
import { DueDate, PriorityBadge } from "../components/Priority";
import { TagPill } from "../components/Tags";
import { errorMessage, SEVERITY_ORDER } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import { useKeys } from "../lib/keys";
import { settingsPath } from "../lib/settingsTabs";
import { allTags } from "../lib/tags";
import { updateLabel } from "../lib/updates";
import {
  DEFAULT_FILTERS,
  loadListView,
  localToday,
  ownerCounts,
  saveListView,
  visiblePrs,
  type ListFilters,
  type SortKey,
  type StatusFilter,
  type VerdictFilter,
} from "../lib/prList";
import type { PrSummary } from "../types";

// Statuses you can set by hand; the posted ones are set by posting.
const SETTABLE = ["new", "analysed", "in_review", "ignored"] as const;

function open(pr: PrSummary) {
  return (e: MouseEvent) => {
    e.preventDefault();
    navigate(`/prs/${pr.id}`);
  };
}

// Where your own review stands: a pill per status; the ones you can set open a dropdown.
const MY_STATUS: Record<string, { label: string; icon: IconName; tone: string }> = {
  new: { label: "New", icon: "dot", tone: "muted" },
  analysed: { label: "Ready to review", icon: "check", tone: "neutral" },
  in_review: { label: "In review", icon: "eye", tone: "accent" },
  ignored: { label: "Ignored", icon: "minus", tone: "muted" },
  posted: { label: "Commented", icon: "send", tone: "ok" },
  approved: { label: "Approved", icon: "check-circle", tone: "ok" },
  changes_requested: { label: "Changes requested", icon: "x-circle", tone: "error" },
};

function StatusCell({ pr, onChanged }: { pr: PrSummary; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const shown = MY_STATUS[pr.my_status] ?? { label: pr.my_status.replace("_", " "), icon: "dot", tone: "neutral" };
  const settable = (SETTABLE as readonly string[]).includes(pr.my_status);
  return (
    <>
      <span
        className={`my-status tone-${shown.tone}${settable ? " is-settable" : ""}`}
        title={settable ? "Your review: change it here" : "Set when you posted a review from Assay"}
      >
        <Icon name={shown.icon} size="sm" />
        {settable ? (
          <>
            <select
              aria-label={`Your review of ${pr.repo}#${pr.number}`}
              value={pr.my_status}
              onChange={(e) => {
                api.setStatus(pr.id, e.target.value).then(onChanged, (err: unknown) => {
                  setError(errorMessage(err));
                });
              }}
            >
              {SETTABLE.map((s) => (
                <option key={s} value={s}>
                  {MY_STATUS[s]?.label ?? s}
                </option>
              ))}
            </select>
            <Icon name="chevron-down" size="sm" className="my-status-caret" />
          </>
        ) : (
          <span>{shown.label}</span>
        )}
      </span>
      {error && <div className="error small">{error}</div>}
    </>
  );
}

const POLL_CHOICES = [0, 5, 15, 30, 60] as const;

const SORT_LABEL: Record<SortKey, string> = {
  risk: "risk",
  repo: "repository",
  updated: "your latest activity",
  priority: "your priority, then the earliest review-by date, then risk",
};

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
    <div className="row wrap update-checks">
      <button type="button" className="btn" onClick={checkNow}>
        <Icon name="commit" />
        Check for new commits
      </button>
      <label className="row small sub">
        Check automatically
        <select
          className="select select-sm"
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
      <span className="xs muted">
        {asked ? "Checking… " : ""}
        {last ? `Last checked ${new Date(last).toLocaleTimeString()}` : "Not checked yet"}
      </span>
      {error && <span className="error small">{error}</span>}
    </div>
  );
}

/** The paste field: PR links or owner/repo#123, several at once. */
function AddPrs({ onAdded, large = false }: { onAdded: () => void; large?: boolean }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);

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
      onAdded();
    } catch (err: unknown) {
      setErrors([errorMessage(err)]);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack add-prs">
      <form
        className={large ? "row add-prs-form is-large" : "card row add-prs-form"}
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        <textarea
          className="input paste"
          aria-label="Pull request URLs"
          placeholder={
            large
              ? "https://github.com/owner/repo/pull/123"
              : "Paste PR links or owner/repo#123 — several at once, separated by spaces or new lines"
          }
          value={text}
          rows={1}
          onChange={(e) => {
            setText(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void add();
            }
          }}
        />
        <button type="submit" className="btn btn-primary btn-lg" disabled={busy || !text.trim()}>
          Analyse
        </button>
      </form>
      {errors.length > 0 && (
        <ul className="notice notice-error error-list" role="alert">
          {errors.map((e) => (
            <li key={e}>{e}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function findingsSentence(pr: PrSummary): string {
  const parts = SEVERITY_ORDER.filter((s) => (pr.severity_counts[s] ?? 0) > 0).map(
    (s) => `${pr.severity_counts[s] ?? 0} ${s}`,
  );
  const findings = parts.length > 0 ? `Findings: ${parts.join(", ")}.` : "No findings.";
  return pr.ci_status === "failure" ? `${findings} CI is failing.` : findings;
}

/** The riskiest analysed PR you have not reviewed yet: what to open next. */
function NextUp({ pr }: { pr: PrSummary }) {
  return (
    <section className="card next-up" aria-labelledby="next-up">
      <span id="next-up" className="label">
        Next up
      </span>
      <RiskBadge score={pr.risk_score} />
      <div className="stack grow next-up-main">
        <div className="row wrap">
          <a href={`/prs/${pr.id}`} className="pr-link" onClick={open(pr)}>
            {pr.title || `${pr.repo}#${pr.number}`}
          </a>
          <span className="mono xs muted">
            {pr.repo}#{pr.number}
          </span>
        </div>
        <span className="small sub">{findingsSentence(pr)}</span>
      </div>
      <VerdictBadge verdict={pr.verdict} />
      <a className="btn" href={`/prs/${pr.id}`} onClick={open(pr)}>
        Open <kbd>Enter</kbd>
      </a>
    </section>
  );
}

function summaryLine(prs: PrSummary[]): string {
  const openCount = prs.filter((pr) => pr.state === "open").length;
  const changes = prs.filter((pr) => pr.verdict === "needs_changes").length;
  const critical = prs.reduce((sum, pr) => sum + (pr.severity_counts.critical ?? 0), 0);
  const parts = [`${openCount} open`];
  if (changes > 0) parts.push(`${changes} need${changes === 1 ? "s" : ""} changes`);
  if (critical > 0) parts.push(`${critical} critical finding${critical === 1 ? "" : "s"}`);
  return parts.join(" · ");
}

export function Dashboard({ version }: { version: number }) {
  const prs = useResource(() => api.listPrs(), String(version));
  const [errors, setErrors] = useState<string[]>([]);
  const [filters, setFilters] = useState<ListFilters>(() => loadListView().filters);
  const [sort, setSort] = useState<SortKey>(() => loadListView().sort);
  const [cursor, setCursor] = useState(-1);

  const all = prs.data ?? [];
  const today = localToday();
  const tags = allTags(all.map((pr) => pr.tags));
  const owners = ownerCounts(all, filters);
  const rows = visiblePrs(all, filters, sort);
  const nextUp = visiblePrs(all, { ...DEFAULT_FILTERS }, "risk").find(
    (pr) => pr.risk_score !== null && pr.run?.status === "done",
  );

  useKeys({
    j: () => {
      setCursor((c) => Math.min(rows.length - 1, c + 1));
    },
    k: () => {
      setCursor((c) => Math.max(0, c - 1));
    },
    Enter: () => {
      const target = rows[cursor] ?? nextUp;
      if (target) navigate(`/prs/${target.id}`);
    },
  });

  const retry = (pr: PrSummary): void => {
    api.analyse(pr.id).then(prs.reload, (err: unknown) => {
      setErrors([errorMessage(err)]);
    });
  };

  const update = (change: Partial<ListFilters>): void => {
    const next = { ...filters, ...change };
    setFilters(next);
    saveListView({ filters: next, sort });
    setCursor(-1);
  };
  const sortHeader = (key: SortKey, label: string) => (
    <button
      type="button"
      className="linkbtn sort-button"
      aria-pressed={sort === key}
      onClick={() => {
        setSort(key);
        saveListView({ filters, sort: key });
      }}
    >
      {label}
      {sort === key ? " ↓" : ""}
    </button>
  );

  if (prs.data && all.length === 0) {
    return (
      <main className="page">
        <section className="card empty-state">
          <h1>Nothing to review yet</h1>
          <p className="sub">
            Paste a pull request link to analyse it. It stays on this computer; nothing is posted until you preview and
            send a review.
          </p>
          <AddPrs onAdded={prs.reload} large />
          <p className="xs muted">
            Or let it add PRs where your review is requested:{" "}
            <a
              href={settingsPath("reviews")}
              onClick={(e) => {
                e.preventDefault();
                navigate(settingsPath("reviews"));
              }}
            >
              Settings › Review requests
            </a>
          </p>
        </section>
      </main>
    );
  }

  return (
    <main className="page stack dashboard">
      <div className="row wrap page-head">
        <div className="stack page-title">
          <h1>Pull requests</h1>
          {prs.data && <p className="sub small">{summaryLine(all)}</p>}
        </div>
        <UpdateChecks prs={all} version={version} />
      </div>

      <AddPrs onAdded={prs.reload} />
      {errors.length > 0 && (
        <p className="notice notice-error" role="alert">
          {errors.join(" ")}
        </p>
      )}

      {nextUp && <NextUp pr={nextUp} />}

      <div className="row wrap filters">
        <div className="search-field">
          <Icon name="search" />
          <input
            className="input"
            type="search"
            aria-label="Filter"
            placeholder="Filter by title, repo or author"
            value={filters.text}
            onChange={(e) => {
              update({ text: e.target.value });
            }}
          />
        </div>
        <select
          className="select"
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
          className="select"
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
        {(owners.length > 1 || filters.owner) && (
          <select
            className="select"
            aria-label="Owner"
            value={filters.owner}
            onChange={(e) => {
              update({ owner: e.target.value });
            }}
          >
            <option value="">Any owner</option>
            {owners.map(({ owner, count }) => (
              <option key={owner} value={owner}>
                {`${owner} (${count})`}
              </option>
            ))}
            {filters.owner && !owners.some((o) => o.owner === filters.owner) && (
              <option value={filters.owner}>{`${filters.owner} (0)`}</option>
            )}
          </select>
        )}
        {(tags.length > 0 || filters.tag) && (
          <select
            className="select"
            aria-label="Tag"
            value={filters.tag}
            onChange={(e) => {
              update({ tag: e.target.value });
            }}
          >
            <option value="">Any tag</option>
            {(tags.includes(filters.tag) || !filters.tag ? tags : [...tags, filters.tag]).map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        )}
        <label className="check">
          <input
            type="checkbox"
            checked={filters.openOnly}
            onChange={(e) => {
              update({ openOnly: e.target.checked });
            }}
          />
          Open only
        </label>
        <span className="xs muted key-hint">
          <kbd>j</kbd> <kbd>k</kbd> move · <kbd>Enter</kbd> open
        </span>
      </div>

      {prs.error && <p className="notice notice-error">{prs.error}</p>}
      {prs.data && rows.length === 0 && (
        <p className="muted">{`No pull requests match (${all.length} hidden by filters).`}</p>
      )}
      {!prs.data && !prs.error && (
        <div className="table-box" aria-busy="true">
          <table className="table">
            <tbody>
              {[0, 1, 2].map((i) => (
                <tr key={i}>
                  <td className="col-risk">
                    <span className="skeleton skeleton-risk" />
                  </td>
                  <td>
                    <span className="skeleton skeleton-title" />
                    <span className="skeleton skeleton-sub" />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > 0 && (
        <div className="table-box">
          <table className="table pr-table" aria-label="Pull requests">
            <thead>
              <tr>
                <th className="col-risk">{sortHeader("risk", "Risk")}</th>
                <th>{sortHeader("repo", "Pull request")}</th>
                <th>{sortHeader("priority", "Priority")}</th>
                <th>Status</th>
                <th>Verdict</th>
                <th>Findings</th>
                <th>Size</th>
                <th>{sortHeader("updated", "My review")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((pr, index) => (
                <tr
                  key={pr.id}
                  aria-selected={index === cursor ? true : undefined}
                  className={pr.run?.status === "waiting" ? "is-waiting" : undefined}
                >
                  <td className="col-risk">
                    <RiskBadge score={pr.risk_score} />
                  </td>
                  <td>
                    <div className="stack pr-cell">
                      <a href={`/prs/${pr.id}`} className="pr-link" onClick={open(pr)}>
                        {pr.title || "(not fetched yet)"}
                      </a>
                      <span className="row wrap xs muted">
                        <a
                          className="row mono pr-external"
                          href={pr.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          title="Open on GitHub"
                        >
                          {pr.repo}#{pr.number}
                          <Icon name="external" size="sm" />
                        </a>
                        {pr.author && <span>· {pr.author}</span>}
                        {pr.ci_status === "failure" && <span className="state-error">· CI failing</span>}
                        {pr.state !== "open" && <span className="tag">{pr.state}</span>}
                        {pr.intake_at && (
                          <span className="tag" title="Added automatically: your review was requested">
                            review requested
                          </span>
                        )}
                        {pr.update && (
                          <span
                            className="tag tag-info"
                            title={`${pr.update.file_count} file(s) in the PR change differently since the analysis`}
                          >
                            <Icon name="commit" size="sm" />
                            {updateLabel(pr.update)}
                          </span>
                        )}
                        {pr.check_error && (
                          <span className="tag tag-warn" title={pr.check_error}>
                            check failed
                          </span>
                        )}
                      </span>
                      {pr.tags.length > 0 && (
                        <span className="row wrap tag-row">
                          {pr.tags.map((t) => (
                            <TagPill
                              key={t}
                              tag={t}
                              title={`Show only PRs tagged ${t}`}
                              onClick={() => {
                                update({ tag: t });
                              }}
                            />
                          ))}
                        </span>
                      )}
                      {pr.run?.status === "failed" && (
                        <div className="row wrap small">
                          <span className="state-error">{pr.run.error}</span>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => {
                              retry(pr);
                            }}
                          >
                            Retry
                          </button>
                        </div>
                      )}
                    </div>
                  </td>
                  <td>
                    <div className="stack priority-cell">
                      <PriorityBadge priority={pr.priority} />
                      <DueDate dueOn={pr.due_on} today={today} />
                    </div>
                  </td>
                  <td>
                    <RunState
                      status={pr.run?.status}
                      stage={pr.run?.stage}
                      stages={pr.run?.stages}
                      progress={pr.run?.progress}
                      job={pr.job}
                      queuePosition={pr.queue_position}
                    />
                  </td>
                  <td>
                    <VerdictBadge verdict={pr.verdict} />
                  </td>
                  <td>
                    <SeverityCounts counts={pr.severity_counts} href={(s) => `/prs/${pr.id}?severity=${s}`} />
                  </td>
                  <td className="mono xs">
                    <span className="state-ok">+{pr.additions}</span> <span className="state-error">−{pr.deletions}</span>
                  </td>
                  <td>
                    <StatusCell pr={pr} onChanged={prs.reload} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > 0 && <p className="xs muted">Sorted by {SORT_LABEL[sort]}.</p>}
    </main>
  );
}
