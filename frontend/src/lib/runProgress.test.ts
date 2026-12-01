import { describe, expect, it } from "vitest";

import type { StageView } from "../types";
import {
  agentCounts,
  agentSeconds,
  formatElapsed,
  groupProgressLabel,
  groupsSummary,
  orderAgents,
  runningStage,
  isActive,
  runSummary,
  stageSteps,
  statusLabel,
} from "./runProgress";

function stage(name: string, state: StageView["state"], started: string | null = null, finished: string | null = null): StageView {
  return { name, state, started_at: started, finished_at: finished };
}

describe("stageSteps", () => {
  it("labels each stage and times the finished ones", () => {
    const steps = stageSteps([
      stage("ingest", "done", "2026-11-21T10:00:00Z", "2026-11-21T10:00:04Z"),
      stage("review", "running", "2026-11-21T10:00:05Z"),
      stage("verdict", "pending"),
    ]);
    expect(steps.map((s) => [s.label, s.state, s.seconds])).toEqual([
      ["Fetch", "done", 4],
      ["Review", "running", null],
      ["Verdict", "pending", null],
    ]);
  });

  it("is empty without stage data", () => {
    expect(stageSteps(undefined)).toEqual([]);
  });
});

describe("runningStage", () => {
  it("reads the running stage from the stage times", () => {
    expect(runningStage({ stage: "triage", stages: [stage("triage", "done"), stage("review", "running")] })).toBe("review");
  });

  it("falls back to the stage after the last finished one", () => {
    expect(runningStage({ stage: "triage" })).toBe("plan");
    expect(runningStage({ stage: "plan" })).toBe("review");
    expect(runningStage({ stage: "" })).toBe("ingest");
    expect(runningStage({ stage: "verdict" })).toBeNull();
  });

  it("is none between stages", () => {
    expect(runningStage({ stage: "triage", stages: [stage("triage", "done"), stage("review", "pending")] })).toBeNull();
  });
});

describe("runSummary", () => {
  const progress = { agents_done: 3, agents_total: 6, verify_done: 4, verify_total: 12 };

  it("counts agents while reviewing", () => {
    expect(runSummary({ status: "running", stage: "triage", stages: [stage("review", "running")], progress })).toBe(
      "Reviewing: 3 of 6 agents done",
    );
  });

  it("counts verifications while verifying", () => {
    expect(runSummary({ status: "running", stage: "rules", stages: [stage("verify", "running")], progress })).toBe("Verifying 4 of 12");
  });

  it("names the stage otherwise", () => {
    expect(runSummary({ status: "running", stage: "review", stages: [stage("explain", "running")], progress })).toBe(
      "Explaining the change",
    );
    expect(runSummary({ status: "running", stage: "" })).toBe("Fetching the PR");
    expect(runSummary({ status: "running", stage: "triage", stages: [stage("review", "pending")] })).toBe("Running");
  });

  it("says queued, and nothing once the run is over", () => {
    expect(runSummary({ status: "queued", stage: "" })).toBe("Queued");
    expect(runSummary({ status: "done", stage: "verdict" })).toBe("");
  });

  it("says until when a paused run waits", () => {
    const now = new Date(2026, 11, 1, 11, 30);
    const until = new Date(2026, 11, 1, 15, 20).toISOString();
    expect(runSummary({ status: "paused", stage: "plan", paused: { until } }, now)).toBe("Paused until 15:20");
    expect(runSummary({ status: "paused", stage: "plan" }, now)).toBe("Paused");
  });
});

describe("isActive", () => {
  it("a paused run is not over", () => {
    expect(isActive("paused")).toBe(true);
    expect(isActive("running")).toBe(true);
    expect(isActive("cancelled")).toBe(false);
    expect(isActive(undefined)).toBe(false);
  });
});

describe("orderAgents", () => {
  it("puts running first, then queued, finished and skipped, keeping planned order", () => {
    const agents = [
      { slug: "a", status: "done" as const },
      { slug: "b", status: "queued" as const },
      { slug: "c", status: "skipped" as const },
      { slug: "d", status: "running" as const },
      { slug: "e", status: "failed" as const },
      { slug: "f", status: "running" as const },
    ];
    expect(orderAgents(agents).map((a) => a.slug)).toEqual(["d", "f", "b", "a", "e", "c"]);
  });
});

describe("statusLabel", () => {
  it("says an unfinished agent of a stopped run did not finish", () => {
    expect(statusLabel("running", true)).toBe("Running");
    expect(statusLabel("running", false)).toBe("Not finished");
    expect(statusLabel("queued", false)).toBe("Not finished");
    expect(statusLabel("refused", false)).toBe("Declined");
  });
});

describe("agentSeconds", () => {
  it("counts from the start while running, else uses the recorded time", () => {
    const now = Date.parse("2026-11-21T10:01:05Z");
    expect(agentSeconds({ status: "running", started_at: "2026-11-21T10:00:00Z", elapsed_seconds: 2 }, now)).toBe(65);
    expect(agentSeconds({ status: "done", started_at: "2026-11-21T10:00:00Z", elapsed_seconds: 12.5 }, now)).toBe(12.5);
    expect(agentSeconds({ status: "queued", started_at: null, elapsed_seconds: null }, now)).toBeNull();
  });
});

describe("formatElapsed", () => {
  it("formats seconds, minutes and hours", () => {
    expect(formatElapsed(null)).toBe("—");
    expect(formatElapsed(8.9)).toBe("8s");
    expect(formatElapsed(65)).toBe("1m 05s");
    expect(formatElapsed(3720)).toBe("1h 02m");
  });
});

describe("agentCounts", () => {
  it("counts by state", () => {
    expect(
      agentCounts([{ status: "running" }, { status: "queued" }, { status: "done" }, { status: "partial" }, { status: "skipped" }]),
    ).toEqual({ running: 1, queued: 1, finished: 2, skipped: 1 });
  });
});

describe("groups", () => {
  it("counts an agent's groups", () => {
    expect(groupProgressLabel({ done: 3, total: 5 })).toBe("3 of 5 groups");
    expect(groupProgressLabel({ done: 7, total: 5 })).toBe("5 of 5 groups");
    expect(groupProgressLabel(null)).toBeNull();
    expect(groupProgressLabel(undefined)).toBeNull();
    expect(groupProgressLabel({ done: 0, total: 0 })).toBeNull();
  });

  it("says how many groups the run was reviewed in", () => {
    expect(groupsSummary({ groups: [1, 2, 3] })).toBe("Reviewed in 3 groups");
    expect(groupsSummary({ groups: [1] })).toBe("Reviewed in 1 group");
    expect(groupsSummary({ groups: [] })).toBeNull();
    expect(groupsSummary(null)).toBeNull();
  });
});
