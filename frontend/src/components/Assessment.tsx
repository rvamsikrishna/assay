import { useState } from "react";

import { agentsApi, api } from "../api";
import { navigate } from "../lib/hooks";
import { useKeys } from "../lib/keys";
import type { AgentView, Finding, PrDetail, Severity, TokenCounts } from "../types";
import { errorMessage, firstOfSeverity, isSetAside, SEVERITY_ORDER } from "../lib/format";
import { compactTokens, inOut, NO_TOKENS, remainder, tokenSplit } from "../lib/tokens";
import { SeverityBadge } from "./Badges";
import { DismissedNotice } from "./DismissedNotice";
import { FindingCard } from "./FindingCard";
import { Icon } from "./Icon";
import { InlineText } from "./InlineText";
import { ReviewPlan } from "./ReviewPlan";
import { RunGroupList } from "./RunGroups";

function AdjustButton({
  agent,
  overrides,
  onChange,
}: {
  agent: AgentView;
  overrides: { add: string[]; remove: string[] };
  onChange: (next: { add: string[]; remove: string[] }) => void;
}) {
  const without = (list: string[]): string[] => list.filter((s) => s !== agent.slug);
  if (overrides.add.includes(agent.slug)) {
    return (
      <button type="button" className="btn btn-sm" onClick={() => { onChange({ ...overrides, add: without(overrides.add) }); }}>
        Undo add
      </button>
    );
  }
  if (overrides.remove.includes(agent.slug)) {
    return (
      <button type="button" className="btn btn-sm" onClick={() => { onChange({ ...overrides, remove: without(overrides.remove) }); }}>
        Undo remove
      </button>
    );
  }
  return agent.status === "skipped" ? (
    <button type="button" className="btn btn-sm" onClick={() => { onChange({ ...overrides, add: [...overrides.add, agent.slug] }); }}>
      Add to this PR
    </button>
  ) : (
    <button type="button" className="btn btn-sm btn-quiet" onClick={() => { onChange({ ...overrides, remove: [...overrides.remove, agent.slug] }); }}>
      Remove from this PR
    </button>
  );
}

const SELECTED_BY: Record<string, string> = {
  rule: "Rule",
  triage: "Triage",
  settings: "Settings",
  user: "You",
};

function bySeverity(a: Finding, b: Finding): number {
  return SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity);
}

function SetAside({ testId, label, findings, onChanged }: { testId?: string; label: string; findings: Finding[]; onChanged: () => void }) {
  if (findings.length === 0) return null;
  return (
    <details className="card set-aside" data-testid={testId}>
      <summary>
        <Icon name="chevron-right" size="sm" className="disclosure-icon" />
        {label} ({findings.length})
      </summary>
      <div className="stack set-aside-body">
        {findings.map((f) => (
          <FindingCard key={f.id} finding={f} onChanged={onChanged} compact />
        ))}
      </div>
    </details>
  );
}

interface Props {
  detail: PrDetail;
  onChanged: () => void;
  onShowInDiff: (finding: Finding) => void;
  /** Start on the first finding of this severity, showing it even if it is speculative or below the strictness. */
  jumpTo?: Severity | null;
  /** Start on this finding, the same way. */
  jumpToFinding?: number | null;
}

export function Assessment({ detail, onChanged, onShowInDiff, jumpTo = null, jumpToFinding = null }: Props) {
  const [target] = useState(() =>
    jumpToFinding !== null
      ? detail.findings.find((f) => f.id === jumpToFinding)
      : jumpTo
        ? firstOfSeverity(detail, jumpTo)
        : undefined,
  );
  const [showSpeculative, setShowSpeculative] = useState(target?.confidence === "speculative");
  const findings = detail.findings;
  const [showBelow, setShowBelow] = useState(target?.below_strictness ?? false);
  const [cursor, setCursor] = useState(-1);
  const [jumpPending, setJumpPending] = useState(target !== undefined);
  const [keyError, setKeyError] = useState<string | null>(null);
  // The last finding you dismissed here: say why, or undo.
  const [lastDismissed, setLastDismissed] = useState<{ id: number; title: string } | null>(null);
  const allowed = findings.filter((f) => !isSetAside(f) && (showBelow || !f.below_strictness));
  const visible = allowed.filter((f) => showSpeculative || f.confidence !== "speculative");
  const hiddenSpeculative = allowed.filter((f) => f.confidence === "speculative").length;
  const belowCount = findings.filter((f) => !isSetAside(f) && f.below_strictness).length;
  const dismissed = findings.filter((f) => f.state === "dismissed");
  const rejected = findings.filter((f) => f.state === "rejected");
  const fixed = findings.filter((f) => f.state === "fixed");
  const hidden = findings.filter((f) => f.state === "suppressed");
  const folded = findings.filter((f) => f.state === "folded");
  const [overrides, setOverridesState] = useState(detail.pr.agent_overrides);
  const [adjustError, setAdjustError] = useState<string | null>(null);
  const ranThisWay = (a: AgentView): boolean =>
    a.status === "skipped" ? overrides.add.includes(a.slug) : overrides.remove.includes(a.slug);
  const pending = detail.agents.some(ranThisWay) && detail.pr.run?.status !== "queued" && detail.pr.run?.status !== "running";

  const withFindings = detail.headings
    .map((heading) => ({ heading, items: visible.filter((f) => f.category === heading.slug).sort(bySeverity) }))
    .filter(({ items }) => items.length > 0);
  // The keyboard walks the findings in the order they are shown.
  const ordered = withFindings.flatMap(({ items }) => items);
  const currentFinding = ordered[cursor];
  // Once, on arrival: the cursor is the user's from then on.
  if (jumpPending && target) {
    setJumpPending(false);
    setCursor(ordered.findIndex((f) => f.id === target.id));
  }

  useKeys({
    n: () => {
      setCursor((c) => Math.min(ordered.length - 1, c + 1));
    },
    p: () => {
      setCursor((c) => Math.max(0, c - 1));
    },
    o: () => {
      if (currentFinding?.in_diff) onShowInDiff(currentFinding);
    },
    i: () => {
      if (!currentFinding) return;
      setKeyError(null);
      api.shortlistFinding(currentFinding.id, !currentFinding.shortlisted).then(onChanged, (err: unknown) => {
        setKeyError(errorMessage(err));
      });
    },
    d: () => {
      if (!currentFinding) return;
      setKeyError(null);
      const dismissed = { id: currentFinding.id, title: currentFinding.title };
      api.setFindingState(currentFinding.id, "dismissed").then(
        () => {
          setLastDismissed(dismissed);
          onChanged();
        },
        (err: unknown) => {
          setKeyError(errorMessage(err));
        },
      );
    },
  });

  const setOverrides = (next: { add: string[]; remove: string[] }): void => {
    setAdjustError(null);
    agentsApi.setForPr(detail.pr.id, next).then(
      (saved) => {
        setOverridesState(saved);
      },
      (err: unknown) => {
        setAdjustError(errorMessage(err));
      },
    );
  };
  const reanalyse = async (): Promise<void> => {
    try {
      await api.analyse(detail.pr.id);
      onChanged();
    } catch (err: unknown) {
      setAdjustError(errorMessage(err));
    }
  };
  const ran = detail.agents.filter((a) => a.status !== "skipped");
  const skipped = detail.agents.filter((a) => a.status === "skipped");

  if (!detail.done_run) {
    return <p className="muted">No finished assessment yet.</p>;
  }

  // Every heading without a finding on show is accounted for in the coverage card.
  const shown = new Set(withFindings.map(({ heading }) => heading.slug));
  const rest = detail.headings.filter((h) => !shown.has(h.slug));
  const clean = rest.filter((h) => h.state === "clean" || h.state === "findings");
  const notChecked = rest.filter((h) => h.state === "not_checked" || h.state === "partial");
  const confirmed = visible.filter((f) => f.verification.status === "confirmed").length;
  const cost = ran.reduce((sum, a) => sum + a.cost_usd, 0);
  const checkTokens = ran.reduce((sum, a) => sum + (a.tokens?.total ?? 0), 0);
  // Triage, the plan, merging, the verdict and the like run outside the checks.
  const usage = detail.token_usage;
  const otherTokens = usage ? remainder(usage, detail.agents.map((a) => a.tokens ?? NO_TOKENS)) : null;
  const otherCost = Math.max(0, detail.done_run.cost_usd - detail.agents.reduce((sum, a) => sum + a.cost_usd, 0));

  return (
    <div className="with-rail assessment">
      <nav className="rail" aria-label="Headings">
        <div className="stack rail-group">
          {withFindings.map(({ heading, items }) => {
            const worst = items[0]?.severity;
            return (
              <a key={heading.slug} href={`#heading-${heading.slug}`} className="rail-link">
                <span>{heading.label}</span>
                {worst && <SeverityBadge severity={worst} count={items.length} />}
              </a>
            );
          })}
        </div>
        {clean.length > 0 && (
          <div className="stack rail-group">
            <span className="label">Nothing found</span>
            {clean.map((h) => (
              <a key={h.slug} href="#coverage" className="rail-link is-quiet">
                <span className="row">
                  <Icon name="check" size="sm" className="state-ok" />
                  {h.label}
                </span>
              </a>
            ))}
          </div>
        )}
        {notChecked.length > 0 && (
          <div className="stack rail-group">
            <span className="label">Not checked</span>
            {notChecked.map((h) => (
              <a key={h.slug} href="#coverage" className="rail-link is-quiet muted">
                <span className="row">
                  <Icon name="minus" size="sm" />
                  {h.label}
                </span>
              </a>
            ))}
          </div>
        )}
        <div className="stack xs muted rail-keys">
          <span>
            <kbd>n</kbd> <kbd>p</kbd> next / previous finding
          </span>
          <span>
            <kbd>i</kbd> shortlist · <kbd>d</kbd> dismiss · <kbd>o</kbd> open in diff
          </span>
        </div>
      </nav>

      <div className="stack rail-main">
        <div className="row wrap assessment-head">
          <p className="assessment-summary">
            <InlineText text={detail.done_run.summary ?? ""} />{" "}
            <span className="sub">
              {visible.length} finding{visible.length === 1 ? "" : "s"}
              {confirmed > 0 && `, ${confirmed} confirmed by the verifier`}.
            </span>
          </p>
          <div className="row wrap">
            <label className="check">
              <input
                type="checkbox"
                checked={showSpeculative}
                onChange={(e) => {
                  setShowSpeculative(e.target.checked);
                }}
              />
              Show speculative findings ({hiddenSpeculative})
            </label>
            {belowCount > 0 && (
              <label className="check" title={detail.strictness.description}>
                <input
                  type="checkbox"
                  checked={showBelow}
                  onChange={(e) => {
                    setShowBelow(e.target.checked);
                  }}
                />
                Show {belowCount} hidden by this repository&apos;s strictness ({detail.strictness.label})
              </label>
            )}
            <span className="xs muted">Hidden by your rules: {hidden.length}</span>
          </div>
        </div>
        {detail.done_run.tracking && (
          <p className="notice notice-info" data-testid="tracking">
            Since the last analysis: {detail.done_run.tracking.new} new, {detail.done_run.tracking.still_open} still open,{" "}
            {detail.done_run.tracking.fixed} fixed.
          </p>
        )}
        {keyError && <p className="error small">{keyError}</p>}
        {lastDismissed && (
          <DismissedNotice
            key={lastDismissed.id}
            finding={lastDismissed}
            onChanged={onChanged}
            onClose={() => {
              setLastDismissed(null);
            }}
          />
        )}

        {withFindings.map(({ heading, items }) => (
          <section
            key={heading.slug}
            id={`heading-${heading.slug}`}
            className="stack heading-group"
            data-testid={`heading-${heading.slug}`}
            aria-labelledby={`heading-${heading.slug}-title`}
          >
            <div className="row heading-group-head">
              <h2 id={`heading-${heading.slug}-title`}>{heading.label}</h2>
              <span className="small sub">
                {items.length} finding{items.length === 1 ? "" : "s"}
                {heading.state === "partial" && " · partly checked"}
              </span>
            </div>
            {heading.reason && heading.state === "partial" && <p className="xs muted">{heading.reason}</p>}
            {items.map((f) => (
              <FindingCard
                key={f.id}
                finding={f}
                onChanged={onChanged}
                onShowInDiff={onShowInDiff}
                onDismissed={setLastDismissed}
                current={f === currentFinding}
              />
            ))}
          </section>
        ))}

        {(clean.length > 0 || notChecked.length > 0) && (
          <section id="coverage" className="card coverage" aria-labelledby="coverage-title">
            <h2 id="coverage-title" className="sr-only">
              Coverage
            </h2>
            <div className="coverage-col">
              <div className="row coverage-head">
                <Icon name="check" className="state-ok" />
                <b>Checked, nothing found</b>
              </div>
              <ul className="stack small">
                {clean.map((h) => (
                  <li key={h.slug} className="row coverage-row" data-testid={`heading-${h.slug}`}>
                    <span>{h.label}</span>
                    {h.state === "findings" ? (
                      <span className="xs muted">only hidden or speculative findings</span>
                    ) : (
                      <span className="mono xs muted">{h.files_examined.join(", ")}</span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
            <div className="coverage-col">
              <div className="row coverage-head">
                <Icon name="minus" className="muted" />
                <b>Not checked</b>
              </div>
              <ul className="stack small">
                {notChecked.map((h) => (
                  <li key={h.slug} className="stack coverage-row-stack" data-testid={`heading-${h.slug}`}>
                    <span>
                      {h.label}
                      {h.state === "partial" && <span className="xs muted"> (partly)</span>}
                    </span>
                    {h.reason && <span className="xs muted">{h.reason}</span>}
                  </li>
                ))}
              </ul>
            </div>
          </section>
        )}

        {detail.linked_findings.length > 0 && (
          <section className="stack heading-group" data-testid="linked-findings">
            <div className="row heading-group-head">
              <h2>From linked PRs ({detail.linked_findings.length})</h2>
            </div>
            <p className="xs muted">Contract findings raised on another PR in this change set whose other side is in this PR.</p>
            {detail.linked_findings.map((f) => (
              <div key={`${f.from_pr.id}:${f.id}`} className="stack">
                <p className="small">
                  From{" "}
                  <a
                    href={`/prs/${f.from_pr.id}`}
                    onClick={(e) => {
                      e.preventDefault();
                      navigate(`/prs/${f.from_pr.id}`);
                    }}
                  >
                    {f.from_pr.label}
                  </a>{" "}
                  <span className="muted">{f.from_pr.title}</span>
                </p>
                <FindingCard finding={f} onChanged={onChanged} compact />
              </div>
            ))}
          </section>
        )}

        <SetAside testId="hidden-list" label="Hidden by your rules" findings={hidden} onChanged={onChanged} />
        <SetAside testId="folded-list" label="Listed under Test gaps" findings={folded} onChanged={onChanged} />
        <SetAside testId="fixed-list" label="Fixed since the last analysis" findings={fixed} onChanged={onChanged} />
        <SetAside testId="rejected-list" label="Rejected by verification" findings={rejected} onChanged={onChanged} />
        <SetAside label="Dismissed" findings={dismissed} onChanged={onChanged} />

        <ReviewPlan plan={detail.review_plan} />

        <details className="card checks" open={pending || undefined}>
          <summary>
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />
            <b>
              Checks: {ran.length} ran, {skipped.length} skipped
            </b>
            <span className="small sub">
              ${cost.toFixed(3)}
              {checkTokens > 0 && ` · ${compactTokens(checkTokens)} tokens`}
            </span>
          </summary>
          <div className="stack checks-body">
            {detail.merge?.error && <p className="notice notice-warn">{detail.merge.error}</p>}
            {detail.done_run.incremental && (
              <p className="small" data-testid="incremental">
                Re-analysis after new commits: re-checked {detail.done_run.incremental.changed.length} changed file(s) and
                kept the results for {detail.done_run.incremental.unchanged_count} unchanged file(s).
              </p>
            )}
            {detail.done_run.groups && detail.done_run.groups.groups.length > 0 && <RunGroupList groups={detail.done_run.groups} />}
            {detail.context_used.checklists_used.length > 0 && (
              <p className="small" data-testid="checklists-used">
                Checklists used: {detail.context_used.checklists_used.join(", ")}
              </p>
            )}
            {pending && (
              <p className="notice notice-info" data-testid="overrides-pending">
                <span>Your changes to the checks apply from the next analysis.</span>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => void reanalyse()}>
                  Re-analyse now
                </button>
                {adjustError && <span className="error"> {adjustError}</span>}
              </p>
            )}
            {!pending && adjustError && <p className="error small">{adjustError}</p>}
            <div className="table-scroll">
              <table className="table table-compact">
                <thead>
                  <tr>
                    <th>Check</th>
                    <th>Status</th>
                    <th>Why</th>
                    <th className="num">Files</th>
                    <th>Not reviewed</th>
                    <th className="num">Cost</th>
                    <th className="num">Tokens</th>
                    <th>This PR</th>
                  </tr>
                </thead>
                <tbody>
                  {[...ran, ...skipped].map((a) => (
                    <tr key={a.slug} data-testid={`agent-${a.slug}`}>
                      <td>
                        <span className="agent-name">{a.name}</span>
                        {a.required && <span className="xs muted"> (required)</span>}
                      </td>
                      <td>
                        <span className={`row ${a.status === "skipped" ? "muted" : a.status === "failed" ? "state-error" : "state-ok"}`}>
                          <Icon name={a.status === "skipped" ? "minus" : a.status === "failed" ? "x-circle" : "check"} size="sm" />
                          {a.status}
                        </span>
                        {a.error && <div className="xs state-warn">{a.error}</div>}
                      </td>
                      <td className="xs sub">
                        <span className="muted">{SELECTED_BY[a.selected_by] ?? a.selected_by}:</span> {a.selection_reason}
                      </td>
                      <td className="num">
                        {a.files_examined.length}
                        {a.files_carried.length > 0 && (
                          <div className="xs muted" title={a.files_carried.join(", ")}>
                            {a.files_carried.length} kept from the last analysis
                          </div>
                        )}
                      </td>
                      <td className="xs muted">
                        {a.files_skipped.map((s) => (
                          <div key={s.path}>
                            <span className="mono">{s.path}</span>: {s.reason}
                          </div>
                        ))}
                      </td>
                      <td className="num">${a.cost_usd.toFixed(3)}</td>
                      <TokensCell tokens={a.tokens} />
                      <td>{a.adjustable && <AdjustButton agent={a} overrides={overrides} onChange={setOverrides} />}</td>
                    </tr>
                  ))}
                  {otherTokens && otherTokens.total > 0 && (
                    <tr data-testid="agent-other-steps">
                      <td>
                        <span className="agent-name">Other steps</span>
                      </td>
                      <td />
                      <td className="xs sub" colSpan={3}>
                        Calls outside the checks: triage, the review plan, explanations, merging and the verdict.
                      </td>
                      <td className="num">${otherCost.toFixed(3)}</td>
                      <TokensCell tokens={otherTokens} />
                      <td />
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </details>
      </div>
    </div>
  );
}

/** An agent's tokens with the cache counted as input; each kind on its own underneath. */
function TokensCell({ tokens }: { tokens: TokenCounts | undefined }) {
  if (!tokens || tokens.total === 0) return <td className="num muted">—</td>;
  return (
    <td className="num token-cell">
      {inOut(tokens)}
      <div className="xs muted">{tokenSplit(tokens)}</div>
    </td>
  );
}
