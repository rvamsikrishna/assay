import { CiAndIssues } from "./CiAndIssues";
import type { PrDetail } from "../types";

interface Props {
  detail: PrDetail;
  onOpenFile: (path: string) => void;
}

export function Overview({ detail, onOpenFile }: Props) {
  const explanation = detail.explanation;
  const summary = detail.done_run?.summary;

  if (!detail.done_run) return <p className="muted">No finished assessment yet.</p>;

  const reviewed = explanation?.walkthrough.filter((w) => !w.skipped) ?? [];
  const skipped = explanation?.walkthrough.filter((w) => w.skipped) ?? [];
  const callSites = detail.snapshot?.call_sites ?? [];

  return (
    <div className="overview">
      {summary && (
        <section>
          <h3>Summary</h3>
          <p>{summary}</p>
        </section>
      )}
      {explanation === null ? (
        <p className="muted">This analysis has no explanation. Re-analyse to get one.</p>
      ) : explanation.error ? (
        <p className="muted">No explanation: {explanation.error}</p>
      ) : (
        <>
          <section>
            <h3>Why</h3>
            <p>{explanation.why || "—"}</p>
          </section>
          <section>
            <h3>How</h3>
            <p>{explanation.how || "—"}</p>
          </section>
          <section>
            <h3>Reading order</h3>
            <ol className="reading-order">
              {reviewed.map((item) => (
                <li key={item.path}>
                  <button
                    type="button"
                    className="link-button mono"
                    onClick={() => {
                      onOpenFile(item.path);
                    }}
                  >
                    {item.path}
                  </button>
                  {item.summary && <span className="file-note"> — {item.summary}</span>}
                </li>
              ))}
            </ol>
            {(detail.context_used.conventions_read.length > 0 || detail.context_used.knowledge_notes > 0) && (
              <p className="muted small">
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
              <p className="muted small">
                Not reviewed: {skipped.map((s) => `${s.path} (${s.skipped ?? ""})`).join(", ")}
              </p>
            )}
          </section>
        </>
      )}
      <CiAndIssues
        ci={detail.snapshot?.signals.ci}
        issues={detail.snapshot?.signals.linked_issues ?? []}
        issuesProblem={detail.snapshot?.signals.linked_issues_problem}
        onOpenFile={onOpenFile}
        paths={detail.snapshot?.paths ?? []}
      />
      {callSites.length > 0 && (
        <section data-testid="call-sites">
          <h3>Code outside the diff that uses what changed</h3>
          <p className="muted small">Found by name, so some may be unrelated; the reviewers saw this list.</p>
          <ul className="call-sites">
            {callSites.map((site) => (
              <li key={site.symbol}>
                <span className="mono">{site.symbol}</span> <span className="muted small">({site.defined_in})</span>:{" "}
                {site.too_common
                  ? `${site.total} references, too common to list`
                  : site.total === 0
                    ? "no references outside the diff"
                    : `${site.total} reference${site.total === 1 ? "" : "s"}`}
                {site.hits.length > 0 && (
                  <ul>
                    {site.hits.map((hit) => (
                      <li key={`${hit.path}:${hit.line}`} className="mono small">
                        {hit.path}:{hit.line} <span className="muted">{hit.text}</span>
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
  );
}
