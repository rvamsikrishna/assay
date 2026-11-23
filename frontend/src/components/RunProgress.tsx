import { Fragment, useEffect, useState } from "react";

import {
  agentCounts,
  agentSeconds,
  formatElapsed,
  groupProgressLabel,
  groupsSummary,
  isActive,
  orderAgents,
  runSummary,
  secondsBetween,
  stageSteps,
  statusLabel,
} from "../lib/runProgress";
import type { LiveAgentView, RunView } from "../types";
import { Icon, type IconName } from "./Icon";
import { RunGroupList } from "./RunGroups";

const SELECTED_BY: Record<string, string> = {
  rule: "Rule",
  triage: "Triage",
  settings: "Settings",
  user: "You",
};

const STATUS_ICON: Record<LiveAgentView["status"], IconName> = {
  queued: "dashed-circle",
  running: "half-circle",
  done: "check",
  partial: "triangle",
  failed: "x-circle",
  refused: "x-circle",
  skipped: "minus",
};

/** The clock, ticking each second while `ticking`, so running times count up. */
function useNow(ticking: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!ticking) return;
    const timer = window.setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [ticking]);
  return now;
}

function clockTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function money(value: number): string {
  return `$${value.toFixed(3)}`;
}

function tokens(agent: LiveAgentView): string {
  if (agent.input_tokens === 0 && agent.output_tokens === 0) return "";
  const k = (n: number): string => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));
  return `${k(agent.input_tokens)} in, ${k(agent.output_tokens)} out`;
}

interface Props {
  run: RunView;
  agents: LiveAgentView[];
}

/**
 * The live view of an analysis: its stages, each agent's state and latest step, and the cost so
 * far. While the run is queued or running it is open; afterwards it stays as a closed summary of
 * how the run went.
 */
export function RunProgress({ run, agents }: Props) {
  const active = isActive(run.status);
  const now = useNow(active);
  const steps = stageSteps(run.stages);
  if (!active && agents.length === 0 && !steps.some((s) => s.seconds !== null)) return null;

  const end = run.finished_at ? Date.parse(run.finished_at) : now;
  const total = run.created_at ? Math.max(0, (end - Date.parse(run.created_at)) / 1000) : null;
  const counts = agentCounts(agents);
  const cap = run.cost_cap ?? null;
  const cost = (
    <span className="small sub" data-testid="run-cost">
      {money(run.cost_usd)} {active ? "so far" : "in all"}
      {cap !== null && <span className="muted"> of a {`$${cap.toFixed(2)}`} cap</span>}
    </span>
  );
  const body = (
    <div className="stack run-progress-body">
      {steps.length > 0 && (
        <ol className="stepper" aria-label="Analysis steps">
          {steps.map((step) => (
            <li key={step.name} className={`step step-${step.state}`} aria-current={step.state === "running" ? "step" : undefined}>
              <span className="step-mark" aria-hidden="true" />
              <span className="step-label">{step.label}</span>
              <span className="xs muted step-time">
                {step.state === "done" ? formatElapsed(step.seconds) : step.state === "running" ? "now" : step.state === "failed" ? "failed" : ""}
              </span>
            </li>
          ))}
        </ol>
      )}
      {active && run.groups && run.groups.groups.length > 0 && <RunGroupList groups={run.groups} />}
      {agents.length > 0 && <AgentTable agents={agents} active={active} now={now} />}
      {active && agents.length === 0 && <p className="small muted">Agents appear here once the checks are chosen.</p>}
    </div>
  );

  if (active) {
    return (
      <section className="card run-progress" aria-labelledby="run-progress-title">
        <div className="row wrap run-progress-head">
          <h2 id="run-progress-title" className="run-progress-title">
            Run progress
          </h2>
          <p className="small run-progress-summary" role="status">
            {runSummary(run)}
          </p>
          <span className="row wrap run-progress-meta">
            {cost}
            <span className="xs muted">{formatElapsed(total)}</span>
          </span>
        </div>
        {body}
      </section>
    );
  }
  return (
    <details className="card run-progress">
      <summary className="row wrap run-progress-head">
        <Icon name="chevron-right" size="sm" className="disclosure-icon" />
        <b className="run-progress-title">How this run went</b>
        <span className="xs sub">
          {formatElapsed(total)} · {counts.finished} agent{counts.finished === 1 ? "" : "s"} ran
          {counts.skipped > 0 && `, ${String(counts.skipped)} skipped`}
          {groupsSummary(run.groups) && ` · ${groupsSummary(run.groups) ?? ""}`}
        </span>
        {cost}
      </summary>
      {body}
    </details>
  );
}

function AgentTable({ agents, active, now }: { agents: LiveAgentView[]; active: boolean; now: number }) {
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const toggle = (slug: string): void => {
    setOpen((previous) => {
      const next = new Set(previous);
      if (next.has(slug)) next.delete(slug);
      else next.add(slug);
      return next;
    });
  };
  return (
    <div className="table-scroll">
      <table className="table table-compact run-agents">
        <caption className="sr-only">Agents in this run</caption>
        <thead>
          <tr>
            <th scope="col">Agent</th>
            <th scope="col">Status</th>
            <th scope="col">Why it runs</th>
            <th scope="col" className="num">
              Time
            </th>
            <th scope="col">Model</th>
            <th scope="col" className="num">
              Cost
            </th>
            <th scope="col">{active ? "Now" : "Last step"}</th>
          </tr>
        </thead>
        <tbody>
          {orderAgents(agents).map((agent) => {
            const expanded = open.has(agent.slug);
            // Queued or running in a run that is over: it will not finish this time.
            const stopped = !active && (agent.status === "queued" || agent.status === "running");
            const stepsId = `agent-steps-${agent.slug}`;
            return (
              <Fragment key={agent.slug}>
                <tr data-testid={`live-agent-${agent.slug}`} className={agent.status === "running" && active ? "is-running" : ""}>
                  <th scope="row" className="agent-name">
                    {agent.name}
                  </th>
                  <td>
                    <span className={`status-chip status-${stopped ? "stopped" : agent.status}`}>
                      <Icon name={STATUS_ICON[agent.status]} size="sm" />
                      {statusLabel(agent.status, active)}
                    </span>
                    {groupProgressLabel(agent.group_progress) && (
                      <div className="xs muted" data-testid={`group-progress-${agent.slug}`}>
                        {groupProgressLabel(agent.group_progress)}
                      </div>
                    )}
                    {agent.error && <div className="xs state-warn">{agent.error}</div>}
                  </td>
                  <td className="xs sub">
                    <span className="muted">{SELECTED_BY[agent.selected_by] ?? agent.selected_by}:</span> {agent.selection_reason}
                  </td>
                  <td className="num">{formatElapsed(agentSeconds(agent, now))}</td>
                  <td className="xs mono">{agent.model ?? "—"}</td>
                  <td className="num">
                    {agent.status === "queued" || agent.status === "skipped" ? "—" : money(agent.cost_usd)}
                    {tokens(agent) && <div className="xs muted">{tokens(agent)}</div>}
                  </td>
                  <td className="xs">
                    <div className="row run-now">
                      <span className="run-now-text">{agent.latest_activity ?? ""}</span>
                      {agent.activity.length > 0 && (
                        <button
                          type="button"
                          className="btn btn-sm btn-quiet"
                          aria-expanded={expanded}
                          aria-controls={stepsId}
                          aria-label={`${agent.name}: steps (${String(agent.activity.length)})`}
                          onClick={() => {
                            toggle(agent.slug);
                          }}
                        >
                          Steps ({agent.activity.length})
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
                {expanded && (
                  <tr className="run-steps-row">
                    <td colSpan={7}>
                      <ol id={stepsId} className="run-steps" aria-label={`${agent.name} steps`}>
                        {agent.activity.map((line, index) => (
                          <li key={index}>
                            <span className="mono xs muted">{clockTime(line.at)}</span> {line.text}
                          </li>
                        ))}
                      </ol>
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      {!active && <Slowest agents={agents} />}
    </div>
  );
}

/** After the run: how long the slowest agents took, as a quick read of where the time went. */
function Slowest({ agents }: { agents: LiveAgentView[] }) {
  const timed = agents
    .filter((agent) => agent.status !== "skipped")
    .map((agent) => ({ agent, seconds: secondsBetween(agent.started_at, agent.finished_at) }))
    .filter((entry): entry is { agent: LiveAgentView; seconds: number } => entry.seconds !== null && entry.seconds >= 1)
    .sort((a, b) => b.seconds - a.seconds)
    .slice(0, 3);
  if (timed.length === 0) return null;
  return (
    <p className="xs sub run-slowest">
      Slowest: {timed.map(({ agent, seconds }) => `${agent.name} ${formatElapsed(seconds)}`).join(", ")}
    </p>
  );
}
