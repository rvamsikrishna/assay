import type { CiAnnotation, CiReport, LinkedIssue } from "../types";
import { Icon } from "./Icon";

interface Props {
  ci: CiReport | null | undefined;
  issues: LinkedIssue[];
  issuesProblem: string | null | undefined;
  /** Opens a file of the PR in the diff, when an annotation points at one. */
  onOpenFile: (path: string) => void;
  paths: string[];
}

function location(a: CiAnnotation): string {
  if (!a.path) return "(no file)";
  if (a.start_line === null) return a.path;
  return a.end_line === null || a.end_line === a.start_line ? `${a.path}:${a.start_line}` : `${a.path}:${a.start_line}-${a.end_line}`;
}

/** What CI reported on the analysed commit, and the issues the PR closes: what the reviewers saw. */
export function CiAndIssues({ ci, issues, issuesProblem, onOpenFile, paths }: Props) {
  const failed = ci?.failed ?? [];
  const pending = ci?.pending ?? [];
  const showCi = ci !== null && ci !== undefined && (ci.status === "unknown" || failed.length > 0 || pending.length > 0);
  if (!showCi && issues.length === 0 && !issuesProblem) return null;
  const inPr = new Set(paths);

  return (
    <div className="stack" data-testid="ci-and-issues">
      {showCi && (
        <section className="card side-card" aria-labelledby="ci-title">
          <div className="row side-card-head">
            <h3 id="ci-title">CI</h3>
            {ci.status !== "unknown" && failed.length > 0 && (
              <span className="row small state-error ci-count">
                <Icon name="x-circle" size="sm" />
                {failed.length} of {ci.total} failed
              </span>
            )}
          </div>
          <p className="xs muted">The reviewers were given this.</p>
          {ci.status === "unknown" && <p className="notice notice-warn">CI could not be read: {ci.problem}.</p>}
          {ci.status !== "unknown" && (
            <>
              <p className="small">
                CI: <strong>{ci.status}</strong>, {failed.length} of {ci.total} checks failed
                {pending.length > 0 && `, still running: ${pending.join(", ")}`}.
              </p>
              <ul className="ci-checks">
                {failed.map((check) => (
                  <li key={`${check.kind}:${check.name}`} className="stack">
                    <span className="row wrap">
                      {check.url ? (
                        <a href={check.url} target="_blank" rel="noopener noreferrer" className="ci-name">
                          {check.name}
                        </a>
                      ) : (
                        <b>{check.name}</b>
                      )}
                      <span className="xs muted">
                        {check.conclusion}
                        {check.title && `: ${check.title}`}
                      </span>
                    </span>
                    {check.annotations.length > 0 && (
                      <ul className="stack ci-annotations">
                        {check.annotations.map((a, index) => (
                          <li key={index} className="stack">
                            <span className="row wrap">
                              <span className={`tag ${a.level === "failure" ? "tag-error" : "tag-warn"}`}>{a.level}</span>
                              {a.title && <b className="mono xs">{a.title}</b>}
                            </span>
                            {a.path && inPr.has(a.path) ? (
                              <button
                                type="button"
                                className="linkbtn loc"
                                onClick={() => {
                                  onOpenFile(a.path);
                                }}
                              >
                                {location(a)}
                              </button>
                            ) : (
                              <span className="mono xs muted">{location(a)}</span>
                            )}
                            {a.message && <code className="xs sub ci-message">{a.message}</code>}
                          </li>
                        ))}
                      </ul>
                    )}
                    {check.log && (
                      <details>
                        <summary className="small">
                          <Icon name="chevron-right" size="sm" className="disclosure-icon" />
                          End of the failed step's log
                        </summary>
                        <pre className="code-block ci-log">{check.log}</pre>
                      </details>
                    )}
                  </li>
                ))}
              </ul>
              {ci.problem && <p className="xs muted">{ci.problem}.</p>}
            </>
          )}
        </section>
      )}
      {(issues.length > 0 || issuesProblem) && (
        <section className="card side-card" aria-labelledby="issue-title">
          <h3 id="issue-title">Linked issue{issues.length === 1 ? "" : "s"}</h3>
          {issuesProblem && <p className="notice notice-warn">Linked issues could not be read: {issuesProblem}.</p>}
          {issues.length > 0 && (
            <ul className="stack linked-issues">
              {issues.map((issue) => (
                <li key={`${issue.repo}#${issue.number}`} className="stack">
                  <span className="row wrap">
                    <span className="xs muted">Closes</span>
                    <a href={issue.url} target="_blank" rel="noopener noreferrer" className="mono small">
                      {issue.repo}#{issue.number}
                    </a>
                    <span className="small">{issue.title}</span>
                  </span>
                  <span className="row wrap">
                    <span className={`tag ${issue.state === "open" ? "tag-ok" : ""}`}>{issue.state}</span>
                    {issue.labels.map((label) => (
                      <span key={label} className="tag">
                        {label}
                      </span>
                    ))}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}
