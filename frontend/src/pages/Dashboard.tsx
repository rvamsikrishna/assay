import { useState } from "react";

import { api } from "../api";
import { RunState, SeverityCounts, VerdictBadge } from "../components/Badges";
import { navigate, useResource } from "../lib/hooks";

export function Dashboard({ version }: { version: number }) {
  const prs = useResource(() => api.listPrs(), String(version));
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [filter, setFilter] = useState("");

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
      setErrors([err instanceof Error ? err.message : String(err)]);
    } finally {
      setBusy(false);
    }
  };

  const needle = filter.trim().toLowerCase();
  const rows = (prs.data ?? []).filter(
    (pr) =>
      !needle ||
      pr.title.toLowerCase().includes(needle) ||
      pr.repo.toLowerCase().includes(needle) ||
      pr.author.toLowerCase().includes(needle),
  );

  return (
    <main className="page">
      <section className="add-prs">
        <h2>Add pull requests</h2>
        <textarea
          aria-label="Pull request URLs"
          placeholder="Paste one or more PR URLs, one per line"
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
          <input
            type="search"
            aria-label="Filter"
            placeholder="Filter by title, repo or author"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value);
            }}
          />
        </div>
        {prs.error && <p className="error">{prs.error}</p>}
        {prs.data && rows.length === 0 && <p className="muted">Nothing here yet.</p>}
        {rows.length > 0 && (
          <table className="pr-table">
            <thead>
              <tr>
                <th>Pull request</th>
                <th>Author</th>
                <th>Status</th>
                <th>Verdict</th>
                <th>Findings</th>
                <th>Size</th>
                <th>Yours</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((pr) => (
                <tr key={pr.id}>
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
                    {pr.run?.status === "failed" && <div className="error small">{pr.run.error}</div>}
                  </td>
                  <td>{pr.author}</td>
                  <td>
                    <RunState status={pr.run?.status} stage={pr.run?.stage} job={pr.job} />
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
                  <td className="small">{pr.my_status.replace("_", " ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </main>
  );
}
