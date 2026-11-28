import { agentsApi } from "../api";
import { navigate, useResource } from "../lib/hooks";
import { cachedShare, compactTokens, tokenSplit } from "../lib/tokens";
import type { CostReport, TokenCounts } from "../types";

function usd(value: number | null): string {
  return value === null ? "—" : `$${value.toFixed(value >= 10 ? 2 : 3)}`;
}

/** A row's tokens: the total, with each kind and the cached share underneath. */
function Tokens({ tokens }: { tokens: TokenCounts }) {
  if (tokens.total === 0) return <td className="muted">—</td>;
  const cached = cachedShare(tokens);
  return (
    <td>
      {compactTokens(tokens.total)} tokens
      <div className="xs muted">
        {tokenSplit(tokens)}
        {cached ? ` (${cached}% cached)` : ""}
      </div>
    </td>
  );
}

export function Costs({ version }: { version: number }) {
  const report = useResource(() => agentsApi.costs(), String(version));
  const data: CostReport | null = report.data;

  return (
    <main className="page costs-page">
      <h2>Costs</h2>
      <p className="muted small">
        Every model call, priced from its token counts and cache use. Tokens count the cache: new input, cache reads,
        cache writes and output together. Days are in UTC.
      </p>
      {report.error && <p className="error">{report.error}</p>}
      {data && (
        <>
          <dl className="cost-totals" data-testid="cost-totals">
            <div>
              <dt>Today</dt>
              <dd>{usd(data.totals.today)}</dd>
            </div>
            <div>
              <dt>Last 7 days</dt>
              <dd>{usd(data.totals.last_7_days)}</dd>
            </div>
            <div>
              <dt>Last 30 days</dt>
              <dd>{usd(data.totals.last_30_days)}</dd>
            </div>
            <div>
              <dt>All time</dt>
              <dd>{usd(data.totals.all_time)}</dd>
            </div>
          </dl>
          {data.by_source?.claude_code && (
            <p className="muted small" data-testid="claude-code-share">
              {usd(data.by_source.claude_code.cost)} of the all-time total ({data.by_source.claude_code.calls} calls) went
              through your Claude Code: Claude Code's estimate of plan usage, not a bill.
            </p>
          )}

          <section>
            <h3>By pull request</h3>
            {data.by_pr.length === 0 ? (
              <p className="muted">Nothing spent yet.</p>
            ) : (
              <table className="cost-table" data-testid="cost-by-pr">
                <thead>
                  <tr>
                    <th>Pull request</th>
                    <th>Analyses</th>
                    <th>Analysis cost</th>
                    <th>Analysis tokens</th>
                    <th>Chat</th>
                    <th>Prompt trials</th>
                    <th>Total</th>
                  </tr>
                </thead>
                <tbody>
                  {data.by_pr.map((row) => (
                    <tr key={row.pr_id}>
                      <td>
                        <a
                          href={`/prs/${row.pr_id}`}
                          onClick={(e) => {
                            e.preventDefault();
                            navigate(`/prs/${row.pr_id}`);
                          }}
                        >
                          {row.label}
                        </a>{" "}
                        <span className="muted small">{row.title}</span>
                      </td>
                      <td>{row.runs}</td>
                      <td>{usd(row.analyses)}</td>
                      <td>{row.analysis_tokens > 0 ? compactTokens(row.analysis_tokens) : "—"}</td>
                      <td>{usd(row.chat)}</td>
                      <td>{usd(row.trials)}</td>
                      <td>
                        <strong>{usd(row.total)}</strong>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          <section>
            <h3>By agent</h3>
            <table className="cost-table" data-testid="cost-by-agent">
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Runs</th>
                  <th>Average per run</th>
                  <th>Reviews</th>
                  <th>Prompt trials</th>
                  <th>Total</th>
                </tr>
              </thead>
              <tbody>
                {data.by_agent.map((row) => (
                  <tr key={row.agent}>
                    <td>{row.agent}</td>
                    <td>{row.runs}</td>
                    <td>{usd(row.average)}</td>
                    <td>{usd(row.reviews)}</td>
                    <td>{usd(row.trials)}</td>
                    <td>{usd(row.total)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <div className="cost-columns">
            <section>
              <h3>By kind of call</h3>
              <table className="cost-table" data-testid="cost-by-purpose">
                <tbody>
                  {data.by_purpose.map((row) => (
                    <tr key={row.purpose}>
                      <td>{row.purpose}</td>
                      <td className="muted small">{row.calls} calls</td>
                      <td>{usd(row.cost)}</td>
                      <Tokens tokens={row.tokens} />
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
            <section>
              <h3>By model</h3>
              <table className="cost-table" data-testid="cost-by-model">
                <tbody>
                  {data.by_model.map((row) => (
                    <tr key={row.model}>
                      <td className="mono">{row.model}</td>
                      <td className="muted small">{row.calls} calls</td>
                      <td>{usd(row.cost)}</td>
                      <Tokens tokens={row.tokens} />
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
            <section>
              <h3>By day</h3>
              <table className="cost-table" data-testid="cost-by-day">
                <tbody>
                  {data.daily
                    .filter((day) => day.cost > 0)
                    .reverse()
                    .map((day) => (
                      <tr key={day.day}>
                        <td>{day.day}</td>
                        <td>{usd(day.cost)}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </section>
          </div>
        </>
      )}
    </main>
  );
}
