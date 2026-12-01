// The live view of an analysis: stage steps, agent order, times and the summary line.

import type { AgentView, LiveAgentView, RunProgress, StageState, StageView } from "../types";
import { pausedLabel } from "./pause";

/** The stages in order (src/assay/pipeline/analysis.py STAGES). */
export const STAGES = [
  "ingest",
  "triage",
  "plan",
  "review",
  "explain",
  "diagram",
  "anchor",
  "merge",
  "track",
  "rules",
  "verify",
  "verdict",
] as const;

const STAGE_LABELS: Record<string, string> = {
  ingest: "Fetch",
  triage: "Choose checks",
  plan: "Plan",
  review: "Review",
  explain: "Explain",
  diagram: "Diagram",
  anchor: "Place findings",
  merge: "Merge",
  track: "Compare",
  rules: "Your rules",
  verify: "Verify",
  verdict: "Verdict",
};

// What the run is doing while a stage runs.
const STAGE_ACTIONS: Record<string, string> = {
  ingest: "Fetching the PR",
  triage: "Choosing checks",
  plan: "Planning the review",
  review: "Reviewing",
  explain: "Explaining the change",
  diagram: "Drawing the diagram",
  anchor: "Placing findings",
  merge: "Merging findings",
  track: "Comparing with the last analysis",
  rules: "Applying your rules",
  verify: "Checking findings",
  verdict: "Deciding the verdict",
};

export function stageLabel(name: string): string {
  return STAGE_LABELS[name] ?? name;
}

export interface Step {
  name: string;
  label: string;
  state: StageState;
  /** Seconds the stage took, once it is done and both times are known. */
  seconds: number | null;
}

/** The stepper: every stage, with its state and how long it took. */
export function stageSteps(stages: StageView[] | undefined): Step[] {
  return (stages ?? []).map((stage) => ({
    name: stage.name,
    label: stageLabel(stage.name),
    state: stage.state,
    seconds: secondsBetween(stage.started_at, stage.finished_at),
  }));
}

export function secondsBetween(start: string | null, end: string | null): number | null {
  if (!start || !end) return null;
  const from = Date.parse(start);
  const to = Date.parse(end);
  if (Number.isNaN(from) || Number.isNaN(to)) return null;
  return Math.max(0, (to - from) / 1000);
}

/** The stage running now: from the stage times, else the one after the last finished. */
export function runningStage(run: { stage: string; stages?: StageView[] | undefined }): string | null {
  const running = run.stages?.find((s) => s.state === "running");
  if (running) return running.name;
  if (run.stages && run.stages.length > 0) return null;
  const index = (STAGES as readonly string[]).indexOf(run.stage);
  return STAGES[index + 1] ?? null;
}

interface RunLike {
  status: string;
  stage: string;
  stages?: StageView[] | undefined;
  progress?: RunProgress | null | undefined;
  paused?: { until: string } | null | undefined;
}

/**
 * One line on what a queued, running or paused analysis is doing, such as "Reviewing: 3 of 6
 * agents done" or "Paused until 15:20".
 */
export function runSummary(run: RunLike, now: Date = new Date()): string {
  if (run.status === "queued") return "Queued";
  if (run.status === "paused") return pausedLabel(run.paused?.until, now);
  if (run.status !== "running") return "";
  const stage = runningStage(run);
  const progress = run.progress;
  if (stage === "review" && progress && progress.agents_total > 0) {
    return `Reviewing: ${String(progress.agents_done)} of ${String(progress.agents_total)} agents done`;
  }
  if (stage === "verify" && progress && progress.verify_total > 0) {
    return `Verifying ${String(Math.min(progress.verify_done, progress.verify_total))} of ${String(progress.verify_total)}`;
  }
  return stage ? (STAGE_ACTIONS[stage] ?? "Running") : "Running";
}

const RANK: Record<AgentView["status"], number> = {
  running: 0,
  queued: 1,
  done: 2,
  partial: 2,
  failed: 2,
  refused: 2,
  skipped: 3,
};

/** Running agents first, then queued, then finished, then skipped; otherwise in planned order. */
export function orderAgents<T extends Pick<AgentView, "status">>(agents: T[]): T[] {
  return agents
    .map((agent, index) => ({ agent, index }))
    .sort((a, b) => RANK[a.agent.status] - RANK[b.agent.status] || a.index - b.index)
    .map(({ agent }) => agent);
}

/** Not over: queued, running, or paused until the usage limit resets. */
export function isActive(status: string | undefined): boolean {
  return status === "queued" || status === "running" || status === "paused";
}

const STATUS_LABELS: Record<AgentView["status"], string> = {
  queued: "Queued",
  running: "Running",
  done: "Done",
  partial: "Partial",
  failed: "Failed",
  refused: "Declined",
  skipped: "Skipped",
};

/** An agent's status in words; queued and running in a run that stopped did not finish. */
export function statusLabel(status: AgentView["status"], runActive: boolean): string {
  if (!runActive && (status === "queued" || status === "running")) return "Not finished";
  return STATUS_LABELS[status];
}

/** Seconds an agent has taken: counted from its start while it runs. */
export function agentSeconds(agent: Pick<LiveAgentView, "status" | "started_at" | "elapsed_seconds">, now: number): number | null {
  if (agent.status === "running" && agent.started_at) {
    const started = Date.parse(agent.started_at);
    if (!Number.isNaN(started)) return Math.max(0, (now - started) / 1000);
  }
  return agent.elapsed_seconds;
}

/** "8s", "1m 05s", "1h 02m"; a dash when unknown. */
export function formatElapsed(seconds: number | null): string {
  if (seconds === null) return "—";
  const whole = Math.floor(seconds);
  if (whole < 60) return `${String(whole)}s`;
  const minutes = Math.floor(whole / 60);
  if (minutes < 60) return `${String(minutes)}m ${String(whole % 60).padStart(2, "0")}s`;
  return `${String(Math.floor(minutes / 60))}h ${String(minutes % 60).padStart(2, "0")}m`;
}

/** An agent's progress through a large PR's groups, such as "3 of 5 groups"; null without groups. */
export function groupProgressLabel(progress: { done: number; total: number } | null | undefined): string | null {
  if (!progress || progress.total < 1) return null;
  return `${String(Math.min(progress.done, progress.total))} of ${String(progress.total)} groups`;
}

/** "Reviewed in 5 groups"; null when the run was reviewed in one go. */
export function groupsSummary(groups: { groups: unknown[] } | null | undefined): string | null {
  const count = groups?.groups.length ?? 0;
  if (count === 0) return null;
  return count === 1 ? "Reviewed in 1 group" : `Reviewed in ${String(count)} groups`;
}

export interface AgentCounts {
  running: number;
  queued: number;
  finished: number;
  skipped: number;
}

export function agentCounts(agents: Pick<AgentView, "status">[]): AgentCounts {
  const counts: AgentCounts = { running: 0, queued: 0, finished: 0, skipped: 0 };
  for (const agent of agents) {
    if (agent.status === "running") counts.running += 1;
    else if (agent.status === "queued") counts.queued += 1;
    else if (agent.status === "skipped") counts.skipped += 1;
    else counts.finished += 1;
  }
  return counts;
}
