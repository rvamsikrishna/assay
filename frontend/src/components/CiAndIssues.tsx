import type { CiAnnotation, CiReport, LinkedIssue } from "../types";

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
    <section data-testid="ci-and-issues">
      <h3>CI and linked issues</h3>
      <p className="muted small">The reviewers were given this.</p>
      {showCi && ci.status === "unknown" && <p className="warn small">CI could not be read: {ci.problem}.</p>}
      {showCi && ci.status !== "unknown" && (
        <>
          <p>
            CI: <strong>{ci.status}</strong>, {failed.length} of {ci.total} checks failed
            {pending.length > 0 && `, still running: ${pending.join(", ")}`}.
          </p>
          <ul className="ci-checks">
            {failed.map((check) => (
              <li key={`${check.kind}:${check.name}`}>
                {check.url ? (
                  <a href={check.url} target="_blank" rel="noopener noreferrer">
                    {check.name}
                  </a>
                ) : (
                  check.name
                )}{" "}
                <span className="muted small">
                  ({check.conclusion}
                  {check.title && `: ${check.title}`})
                </span>
                {check.log && (
                  <details>
                    <summary className="small">End of the failed step's log</summary>
                    <pre className="range-diff">{check.log}</pre>
                  </details>
                )}
                {check.annotations.length > 0 && (
                  <ul>
                    {check.annotations.map((a, index) => (
                      <li key={index} className="small">
                        <span className={a.level === "failure" ? "error" : "warn"}>[{a.level}]</span>{" "}
                        {a.path && inPr.has(a.path) ? (
                          <button
                            type="button"
                            className="link-button mono"
                            onClick={() => {
                              onOpenFile(a.path);
                            }}
                          >
                            {location(a)}
                          </button>
                        ) : (
                          <span className="mono">{location(a)}</span>
                        )}{" "}
                        {a.title && <strong>{a.title}</strong>} {a.message}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
          {ci.problem && <p className="muted small">{ci.problem}.</p>}
        </>
      )}
      {issuesProblem && <p className="warn small">Linked issues could not be read: {issuesProblem}.</p>}
      {issues.length > 0 && (
        <ul className="linked-issues">
          {issues.map((issue) => (
            <li key={`${issue.repo}#${issue.number}`}>
              Closes{" "}
              <a href={issue.url} target="_blank" rel="noopener noreferrer" className="mono">
                {issue.repo}#{issue.number}
              </a>{" "}
              {issue.title} <span className="muted small">({issue.state})</span>
              {issue.labels.map((label) => (
                <span key={label} className="badge">
                  {label}
                </span>
              ))}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
