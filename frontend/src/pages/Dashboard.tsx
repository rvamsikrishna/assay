import { useState, type MouseEvent } from "react";

import { api, updatesApi } from "../api";
import { RiskBadge, RunState, SeverityCounts, VerdictBadge } from "../components/Badges";
import { Icon, type IconName } from "../components/Icon";
import { DueDate, PriorityBadge } from "../components/Priority";
import { StateSelect } from "../components/StateSelect";
import { TagPill } from "../components/Tags";
import { featureStatus, featureTotals, groupRows, loadClosed, saveClosed, type ListRow } from "../lib/features";
import { errorMessage, SEVERITY_ORDER } from "../lib/format";
import { splitPaste } from "../lib/paste";
import { navigate, useResource } from "../lib/hooks";
import { useKeys } from "../lib/keys";
import { settingsPath } from "../lib/settingsTabs";
import { allTags } from "../lib/tags";
import { followUpSummary } from "../lib/followUp";
import { updateLabel } from "../lib/updates";
import {
  DEFAULT_FILTERS,
  loadListView,
  localToday,
  ownerCounts,
  stateCounts,
  saveListView,
  visiblePrs,
  type ListFilters,
  type SortKey,
  type StatusFilter,
  type VerdictFilter,
} from "../lib/prList";
import type { FeatureKind, PrSummary } from "../types";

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

interface PrRowProps {
  pr: PrSummary;
  inFeature: boolean;
  selected: boolean;
  today: string;
  onTag: (tag: string) => void;
  onRetry: (pr: PrSummary) => void;
  onChanged: () => void;
}

/** One PR in the list; inside an open feature it is indented under the feature's row. */
function PrRow({ pr, inFeature, selected, today, onTag, onRetry, onChanged }: PrRowProps) {
  return (
    <tr
      aria-selected={selected ? true : undefined}
      className={
        [pr.run?.status === "waiting" ? "is-waiting" : "", inFeature ? "is-feature-member" : ""]
          .filter(Boolean)
          .join(" ") || undefined
      }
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
            {pr.follow_up && (
              <span
                className={`fu-pill is-${pr.follow_up.remaining === 0 ? "ok" : pr.follow_up.replies_waiting > 0 ? "warn" : "info"}`}
                title="Your posted comments: open the PR's Follow-up tab for each one"
                data-testid="follow-up-summary"
              >
                {followUpSummary(pr.follow_up)}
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
                    onTag(t);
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
                  onRetry(pr);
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
          pausedUntil={pr.run?.paused?.until}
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
        <StatusCell pr={pr} onChanged={onChanged} />
      </td>
    </tr>
  );
}

/** A feature: its PRs together, with the worst verdict, the highest risk and the totals. */
function FeatureRow({
  row,
  selected,
  onToggle,
}: {
  row: Extract<ListRow, { kind: "feature" }>;
  selected: boolean;
  onToggle: () => void;
}) {
  const totals = featureTotals(row.prs);
  const href = `/features/${row.feature.id}`;
  const hidden = row.feature.member_count - row.prs.length;
  return (
    <tr className="feature-row" aria-selected={selected ? true : undefined}>
      <td className="col-risk">
        <RiskBadge score={totals.risk} />
      </td>
      <td>
        <div className="stack pr-cell">
          <span className="row feature-title">
            <button
              type="button"
              className="btn btn-quiet btn-icon feature-toggle"
              aria-expanded={row.expanded}
              aria-label={`${row.expanded ? "Hide" : "List"} the pull requests of ${row.feature.label}`}
              onClick={onToggle}
            >
              <Icon name={row.expanded ? "chevron-down" : "chevron-right"} size="sm" />
            </button>
            <span className="tag tag-feature">{row.feature.kind === "batch" ? "Batch" : "Feature"}</span>
            <a
              href={href}
              className="pr-link"
              onClick={(e) => {
                e.preventDefault();
                navigate(href);
              }}
            >
              {row.feature.label}
            </a>
          </span>
          <span className="xs muted">
            {row.expanded
              ? `${row.prs.length} PR${row.prs.length === 1 ? "" : "s"}`
              : row.prs.map((pr) => `${pr.repo}#${pr.number}`).join(" · ")}
            {hidden > 0 ? ` · ${hidden} more hidden by filters` : ""}
          </span>
        </div>
      </td>
      <td />
      <td className="small sub">{featureStatus(totals, row.prs.length)}</td>
      <td>
        <VerdictBadge verdict={totals.verdict} />
      </td>
      <td>
        <SeverityCounts counts={totals.severity} href={() => href} />
      </td>
      <td className="mono xs">
        <span className="state-ok">+{totals.additions}</span> <span className="state-error">−{totals.deletions}</span>
      </td>
      <td />
    </tr>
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

/**
 * The paste field: PR links or owner/repo#123, several at once, with anything else you type as
 * the reviewers' focus. Two or more PRs can be reviewed as one feature or one batch.
 */
type Grouping = "separate" | FeatureKind;

function parseGrouping(value: string): Grouping {
  return value === "feature" || value === "batch" ? value : "separate";
}

function AddPrs({ onAdded, large = false }: { onAdded: () => void; large?: boolean }) {
  const [text, setText] = useState("");
  const [grouping, setGrouping] = useState<Grouping>("separate");
  const [featureName, setFeatureName] = useState("");
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const pasted = splitPaste(text);
  const kind = grouping !== "separate" && pasted.links.length >= 2 ? grouping : null;
  const noun = kind === "batch" ? "Batch" : "Feature";

  const add = async (): Promise<void> => {
    if (pasted.links.length === 0) {
      if (text.trim()) setErrors(["No pull request link found. Paste a github.com PR link or owner/repo#123."]);
      return;
    }
    setBusy(true);
    setErrors([]);
    try {
      const result = await api.addPrs(pasted.links, {
        note: pasted.note,
        feature: kind !== null,
        featureName,
        kind: kind ?? "feature",
      });
      setErrors(result.errors.map((e) => `${e.url}: ${e.error}`));
      if (result.errors.length === 0) {
        setText("");
        setFeatureName("");
        setGrouping("separate");
      }
      onAdded();
      if (result.feature_id !== null) navigate(`/features/${result.feature_id}`);
    } catch (err: unknown) {
      setErrors([errorMessage(err)]);
    } finally {
      setBusy(false);
    }
  };

  const lines = Math.min(6, text.split("\n").length);
  return (
    <div className="stack add-prs">
      <form
        className={large ? "stack add-prs-form is-large" : "card stack add-prs-form"}
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        <div className="row add-prs-row">
          <textarea
            className="input paste"
            aria-label="Pull request URLs"
            placeholder={
              large
                ? "https://github.com/owner/repo/pull/123"
                : "Paste PR links or owner/repo#123, several at once. Add a note on what to focus on; Shift+Enter for a new line."
            }
            value={text}
            rows={lines}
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
            {kind === null ? "Analyse" : `Analyse ${noun.toLowerCase()}`}
          </button>
        </div>
        {(pasted.note || pasted.links.length >= 2) && (
          <div className="row wrap small paste-summary" aria-label="What will be analysed">
            <span className="sub">
              {pasted.links.length === 1 ? "1 pull request" : `${pasted.links.length} pull requests`}
            </span>
            {pasted.note && (
              <span className="paste-note" title={pasted.note}>
                <Icon name="eye" size="sm" />
                Focus: {pasted.note.length > 90 ? `${pasted.note.slice(0, 90)}…` : pasted.note}
              </span>
            )}
            {pasted.links.length >= 2 && (
              <select
                className="input input-sm"
                aria-label="How to review them"
                value={grouping}
                onChange={(e) => {
                  setGrouping(parseGrouping(e.target.value));
                }}
              >
                <option value="separate">Each on its own</option>
                <option value="feature">As one feature: one change split across PRs</option>
                <option value="batch">As one batch: the same change in each repository</option>
              </select>
            )}
            {kind !== null && (
              <input
                className="input input-sm feature-name"
                aria-label={`${noun} name`}
                placeholder={`${noun} name (optional)`}
                maxLength={200}
                value={featureName}
                onChange={(e) => {
                  setFeatureName(e.target.value);
                }}
              />
            )}
          </div>
        )}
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
  const [closed, setClosed] = useState<Set<number>>(() => loadClosed());
  const listRows = groupRows(rows, closed);
  const toggle = (id: number): void => {
    const next = new Set(closed);
    if (!next.delete(id)) next.add(id);
    setClosed(next);
    saveClosed(next);
  };
  const nextUp = visiblePrs(all, { ...DEFAULT_FILTERS }, "risk").find(
    (pr) => pr.risk_score !== null && pr.run?.status === "done",
  );

  useKeys({
    j: () => {
      setCursor((c) => Math.min(listRows.length - 1, c + 1));
    },
    k: () => {
      setCursor((c) => Math.max(0, c - 1));
    },
    Enter: () => {
      const row = listRows[cursor];
      if (row?.kind === "feature") navigate(`/features/${row.feature.id}`);
      else if (row) navigate(`/prs/${row.pr.id}`);
      else if (nextUp) navigate(`/prs/${nextUp.id}`);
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

      {/* Only once the list has loaded: an empty list swaps in the empty state's own box, and
          anything typed here before that would be lost. */}
      {(prs.data !== null || prs.error !== null) && <AddPrs onAdded={prs.reload} />}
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
        <StateSelect
          value={filters.state}
          counts={stateCounts(all, filters)}
          onChange={(state) => {
            update({ state });
          }}
        />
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
              {listRows.map((row, index) =>
                row.kind === "feature" ? (
                  <FeatureRow
                    key={`feature-${row.feature.id}`}
                    row={row}
                    selected={index === cursor}
                    onToggle={() => {
                      toggle(row.feature.id);
                    }}
                  />
                ) : (
                  <PrRow
                    key={row.pr.id}
                    pr={row.pr}
                    inFeature={row.inFeature}
                    selected={index === cursor}
                    today={today}
                    onTag={(t) => {
                      update({ tag: t });
                    }}
                    onRetry={retry}
                    onChanged={prs.reload}
                  />
                ),
              )}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > 0 && <p className="xs muted">Sorted by {SORT_LABEL[sort]}.</p>}
    </main>
  );
}
