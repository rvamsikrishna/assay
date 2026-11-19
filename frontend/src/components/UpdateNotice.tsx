import { rangeDiffSummary, updateSentence } from "../lib/updates";
import type { PrUpdateDetail } from "../types";

interface Props {
  update: PrUpdateDetail;
  working: boolean;
  onReanalyse: () => void;
}

/** What changed on GitHub since the analysis shown below it. */
export function UpdateNotice({ update, working, onReanalyse }: Props) {
  const shown = update.files.length;
  return (
    <section className="update-notice" aria-label="Changes since this analysis">
      <p>
        <strong>{updateSentence(update)}</strong>{" "}
        <span className="mono small muted">
          {update.from_head.slice(0, 7)} → {update.to_head.slice(0, 7)}
        </span>
      </p>
      <p className="small muted">The assessment, diff and drafts below are for the analysed commit.</p>
      {shown > 0 && (
        <details>
          <summary>
            Files that change differently ({update.file_count}
            {update.file_count > shown ? `, first ${shown} shown` : ""})
          </summary>
          <ul className="mono small">
            {update.files.map((path) => (
              <li key={path}>{path}</li>
            ))}
          </ul>
        </details>
      )}
      {update.commits.length > 0 && (
        <details>
          <summary>
            {update.kind === "new_commits" ? "New commits" : "Commits now in the PR"} ({update.commits.length}
            {update.commit_count_capped ? "+" : ""})
          </summary>
          <ul className="small">
            {update.commits.map((commit) => (
              <li key={commit.sha}>
                <span className="mono">{commit.sha.slice(0, 7)}</span> {commit.subject}{" "}
                <span className="muted">{commit.author}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {update.range_diff && (
        <details>
          <summary>
            Range-diff: {rangeDiffSummary(update.range_diff.counts)}
            {update.range_diff.truncated ? " (output shortened)" : ""}
          </summary>
          <pre className="range-diff">{update.range_diff.text}</pre>
        </details>
      )}
      <div className="actions">
        <button type="button" className="primary" onClick={onReanalyse} disabled={working}>
          {working ? "Analysing…" : "Re-analyse at the new head"}
        </button>
      </div>
    </section>
  );
}
