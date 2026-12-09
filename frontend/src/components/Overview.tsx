import type { ReactNode } from "react";

import { inView, SEVERITY_ORDER } from "../lib/format";
import type { PrDetail, Severity } from "../types";
import { SeverityBadge } from "./Badges";
import { CiAndIssues } from "./CiAndIssues";
import { Icon } from "./Icon";
import { InlineText } from "./InlineText";

interface Props {
  detail: PrDetail;
  onOpenFile: (path: string) => void;
  /** The related-changes panel, shown in the side column. */
  related?: ReactNode;
}

function FileBadges({ counts }: { counts: Partial<Record<Severity, number>> | undefined }) {
  if (!counts) return null;
  return (
    <span className="row file-badges">
      {SEVERITY_ORDER.filter((s) => (counts[s] ?? 0) > 0).map((s) => (
        <SeverityBadge key={s} severity={s} count={counts[s] ?? 0} />
      ))}
    </span>
  );
}


const CLAIM_LABEL = { done: "Done", partly: "Partly", missing: "Missing", unclear: "Unclear" } as const;

export function Overview({ detail, onOpenFile, related }: Props) {
  const explanation = detail.explanation;
  const summary = detail.done_run?.summary;

  if (!detail.done_run) return <p className="muted">No finished assessment yet.</p>;

  const reviewed = explanation?.walkthrough.filter((w) => !w.skipped) ?? [];
  const skipped = explanation?.walkthrough.filter((w) => w.skipped) ?? [];
  const callSites = detail.snapshot?.call_sites ?? [];
  const byFile = new Map<string, Partial<Record<Severity, number>>>();
  for (const f of detail.findings) {
    if (!f.path || !inView(f)) continue;
    const counts = byFile.get(f.path) ?? {};
    counts[f.severity] = (counts[f.severity] ?? 0) + 1;
    byFile.set(f.path, counts);
  }

  return (
    <div className="two-col overview">
      <div className="stack col-main">
        <article className="card summary-card">
          {summary && (
            <div className="stack">
              <div className="label">Summary</div>
              <p className="summary-lead">
                <InlineText text={summary} />
              </p>
            </div>
          )}
          {explanation === null ? (
            <p className="muted">This analysis has no explanation. Re-analyse to get one.</p>
          ) : explanation.error ? (
            <p className="muted">No explanation: {explanation.error}</p>
          ) : (
            <div className="why-how">
              <div className="stack">
                <h3>Why</h3>
                <p className="sub prose">{explanation.why ? <InlineText text={explanation.why} /> : "—"}</p>
              </div>
              <div className="stack">
                <h3>How</h3>
                <p className="sub prose">{explanation.how ? <InlineText text={explanation.how} /> : "—"}</p>
              </div>
            </div>
          )}
        </article>

        {explanation && !explanation.error && (explanation.claims.length > 0 || explanation.beyond.length > 0) && (
          <section className="card section-card" aria-labelledby="does-what-it-says" data-testid="intent">
            <div className="section-title">
              <h3 id="does-what-it-says" className="row">
                <Icon name="check" className="muted" />
                Does it do what it says
              </h3>
            </div>
            {explanation.claims.length > 0 && (
              <ul className="stack claims">
                {explanation.claims.map((c) => (
                  <li key={c.claim} className="row wrap">
                    <span className={`tag claim-${c.status}`}>{CLAIM_LABEL[c.status]}</span>
                    <span className="small">{c.claim}</span>
                    {c.where && <span className="mono xs muted">{c.where}</span>}
                  </li>
                ))}
              </ul>
            )}
            {explanation.beyond.length > 0 && (
              <div className="stack">
                <p className="xs muted">Not mentioned in the description:</p>
                <ul className="small beyond">
                  {explanation.beyond.map((b) => (
                    <li key={b}>{b}</li>
                  ))}
                </ul>
              </div>
            )}
            <p className="xs muted section-foot">Read by the model from the description, linked issues and the diff.</p>
          </section>
        )}

        {explanation && !explanation.error && (
          <section className="card section-card" aria-labelledby="reading-order">
            <div className="section-title">
              <h3 id="reading-order" className="row">
                <Icon name="list" className="muted" />
                Reading order
              </h3>
            </div>
            <ol className="reading-order">
              {reviewed.map((item, index) => (
                <li key={item.path}>
                  <span className="mono muted">{index + 1}</span>
                  <button
                    type="button"
                    className="linkbtn mono"
                    onClick={() => {
                      onOpenFile(item.path);
                    }}
                  >
                    {item.path}
                  </button>
                  <span className="sub small">
                    <InlineText text={item.summary} />
                  </span>
                  <FileBadges counts={byFile.get(item.path)} />
                </li>
              ))}
            </ol>
            {(detail.context_used.conventions_read.length > 0 || detail.context_used.knowledge_notes > 0) && (
              <p className="xs muted section-foot">
                Also used:{" "}
                {[
                  ...detail.context_used.conventions_read,
                  ...(detail.context_used.knowledge_notes > 0
                    ? [`${detail.context_used.knowledge_notes} knowledge note${detail.context_used.knowledge_notes === 1 ? "" : "s"}`]
                    : []),
                ].join(", ")}
              </p>
            )}
            {skipped.length > 0 && (
              <p className="xs muted section-foot">
                Not reviewed: {skipped.map((s) => `${s.path} (${s.skipped ?? ""})`).join(", ")}
              </p>
            )}
          </section>
        )}

        {callSites.length > 0 && (
          <section className="card section-card" data-testid="call-sites" aria-labelledby="callers">
            <div className="section-title">
              <h3 id="callers" className="row">
                <Icon name="callers" className="muted" />
                Code outside the diff that uses what changed
              </h3>
            </div>
            <p className="xs muted">Found by name, so some may be unrelated; the reviewers saw this list.</p>
            <ul className="stack call-sites">
              {callSites.map((site) => (
                <li key={site.symbol} className="stack">
                  <span className="row wrap">
                    <b className="mono small">{site.symbol}</b>{" "}
                    <span className="xs muted">
                      ({site.defined_in}):{" "}
                      {site.too_common
                        ? `${site.total} references, too common to list`
                        : site.total === 0
                          ? "no references outside the diff"
                          : `${site.total} reference${site.total === 1 ? "" : "s"}`}
                    </span>
                  </span>
                  {site.hits.length > 0 && (
                    <ul className="code-block call-hits">
                      {site.hits.map((hit) => (
                        <li key={`${hit.path}:${hit.line}`}>
                          <span className="loc">
                            {hit.path}:{hit.line}
                          </span>{" "}
                          <span>{hit.text}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      <aside className="stack col-side" aria-label="Context">
        <CiAndIssues
          ci={detail.snapshot?.signals.ci}
          issues={detail.snapshot?.signals.linked_issues ?? []}
          issuesProblem={detail.snapshot?.signals.linked_issues_problem}
          onOpenFile={onOpenFile}
          paths={detail.snapshot?.paths ?? []}
        />
        {related}
      </aside>
    </div>
  );
}
