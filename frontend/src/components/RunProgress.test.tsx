import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { makeAgent } from "../test-fixtures";
import type { LiveAgentView, RunView, StageView } from "../types";
import { RunProgress } from "./RunProgress";

function live(overrides: Partial<LiveAgentView> = {}): LiveAgentView {
  return {
    ...makeAgent(),
    started_at: "2026-11-21T10:00:05+00:00",
    finished_at: "2026-11-21T10:00:35+00:00",
    elapsed_seconds: 30,
    model: "claude-sonnet-5-5",
    input_tokens: 12000,
    output_tokens: 800,
    activity: [
      { at: "2026-11-21T10:00:05+00:00", text: "waiting for the model" },
      { at: "2026-11-21T10:00:20+00:00", text: "writing findings" },
      { at: "2026-11-21T10:00:35+00:00", text: "found 2 findings" },
    ],
    latest_activity: "found 2 findings",
    ...overrides,
  };
}

function stage(name: string, state: StageView["state"], started: string | null = null, finished: string | null = null): StageView {
  return { name, state, started_at: started, finished_at: finished };
}

function run(overrides: Partial<RunView> = {}): RunView {
  return {
    id: 2,
    status: "running",
    stage: "triage",
    error: null,
    verdict: null,
    verdict_reason: null,
    summary: null,
    cost_usd: 0.123,
    cost_cap: 5,
    created_at: "2026-11-21T10:00:00+00:00",
    finished_at: null,
    stages: [
      stage("ingest", "done", "2026-11-21T10:00:00+00:00", "2026-11-21T10:00:02+00:00"),
      stage("triage", "done", "2026-11-21T10:00:02+00:00", "2026-11-21T10:00:05+00:00"),
      stage("review", "running", "2026-11-21T10:00:05+00:00"),
      stage("verdict", "pending"),
    ],
    progress: { agents_done: 1, agents_total: 3, verify_done: 0, verify_total: 0 },
    ...overrides,
  };
}

const RUNNING = [
  live(),
  live({
    slug: "correctness",
    name: "Correctness",
    status: "running",
    finished_at: null,
    elapsed_seconds: 4,
    cost_usd: 0,
    input_tokens: 0,
    output_tokens: 0,
    activity: [{ at: "2026-11-21T10:00:05+00:00", text: "waiting for the model" }],
    latest_activity: "waiting for the model",
  }),
  live({
    slug: "api",
    name: "API",
    status: "queued",
    started_at: null,
    finished_at: null,
    elapsed_seconds: null,
    selected_by: "triage",
    selection_reason: "touches routes",
    activity: [],
    latest_activity: null,
    cost_usd: 0,
    input_tokens: 0,
    output_tokens: 0,
  }),
  live({ slug: "database", name: "Database", status: "skipped", selection_reason: "no schema change", activity: [], latest_activity: null }),
];

describe("RunProgress while running", () => {
  it("shows the summary, stages, cost against the cap and each agent", () => {
    render(<RunProgress run={run()} agents={RUNNING} />);
    expect(screen.getByRole("heading", { name: "Run progress" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Reviewing: 1 of 3 agents done");
    expect(screen.getByTestId("run-cost")).toHaveTextContent("$0.123 so far of a $5.00 cap");

    const stages = screen.getByRole("list", { name: "Analysis steps" });
    const items = within(stages).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual(["Fetch2s", "Choose checks3s", "Reviewnow", "Verdict"]);
    expect(items[2]).toHaveAttribute("aria-current", "step");

    const table = screen.getByRole("table", { name: "Agents in this run" });
    const names = within(table)
      .getAllByRole("rowheader")
      .map((cell) => cell.textContent);
    // Running first, then queued, then finished, then skipped.
    expect(names).toEqual(["Correctness", "API", "Security", "Database"]);
    const correctness = screen.getByTestId("live-agent-correctness");
    expect(correctness).toHaveTextContent("Running");
    expect(correctness).toHaveTextContent("waiting for the model");
    expect(correctness).toHaveTextContent("claude-sonnet-5-5");
    const api = screen.getByTestId("live-agent-api");
    expect(api).toHaveTextContent("Queued");
    expect(api).toHaveTextContent("Triage: touches routes");
    expect(screen.getByTestId("live-agent-security")).toHaveTextContent("$0.05012.0k in, 800 out");
  });

  it("opens an agent's steps", async () => {
    const user = userEvent.setup();
    render(<RunProgress run={run()} agents={RUNNING} />);
    const toggle = screen.getByRole("button", { name: "Security: steps (3)" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const steps = screen.getByRole("list", { name: "Security steps" });
    const lines = within(steps).getAllByRole("listitem");
    expect(lines).toHaveLength(3);
    // Each line is its local time, then the step.
    expect(lines[0]).toHaveTextContent(/waiting for the model$/);
    expect(lines[2]).toHaveTextContent(/found 2 findings$/);
    await user.click(toggle);
    expect(screen.queryByRole("list", { name: "Security steps" })).not.toBeInTheDocument();
  });

  it("waits for the checks to be chosen while queued", () => {
    render(<RunProgress run={run({ status: "queued", stage: "", stages: [], progress: null })} agents={[]} />);
    expect(screen.getByRole("status")).toHaveTextContent("Queued");
    expect(screen.getByText("Agents appear here once the checks are chosen.")).toBeInTheDocument();
  });
});

describe("RunProgress after the run", () => {
  it("stays as a closed summary of how the run went", async () => {
    const user = userEvent.setup();
    const finished = run({
      status: "done",
      stage: "verdict",
      finished_at: "2026-11-21T10:02:05+00:00",
      cost_usd: 0.4,
      progress: null,
      stages: [stage("ingest", "done", "2026-11-21T10:00:00+00:00", "2026-11-21T10:00:02+00:00")],
    });
    render(<RunProgress run={finished} agents={[live(), live({ slug: "database", name: "Database", status: "skipped" })]} />);
    const summary = screen.getByText("How this run went");
    const details = summary.closest("details");
    expect(details).not.toHaveAttribute("open");
    expect(details).toHaveTextContent("2m 05s · 1 agent ran, 1 skipped");
    expect(screen.getByTestId("run-cost")).toHaveTextContent("$0.400 in all of a $5.00 cap");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    await user.click(summary);
    expect(details).toHaveAttribute("open");
    expect(screen.getByText("Slowest: Security 30s")).toBeInTheDocument();
  });

  it("says agents of a failed run did not finish", () => {
    const failed = run({ status: "failed", progress: null });
    render(<RunProgress run={failed} agents={[live({ status: "running", finished_at: null })]} />);
    expect(screen.getByTestId("live-agent-security")).toHaveTextContent("Not finished");
  });

  it("draws nothing for an old run with no times or agents", () => {
    const { container } = render(<RunProgress run={run({ status: "done", stages: [stage("ingest", "done")] })} agents={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
