import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { agentsApi } from "../api";
import * as hooks from "../lib/hooks";
import type { AgentDetail, AgentList, AgentSummary, Trial, TrialItem, TrialList } from "../types";
import { AgentPage, Agents, NewAgentPage } from "./Agents";

const CATEGORIES = { security: "Security risks", tests: "Tests", correctness: "Correctness" };
const NO_OUTCOMES = {
  addressed: 0,
  pushed_back: 0,
  address_rate: null,
  dismissed_because: {},
  cost_usd: 0,
  cost_per_addressed: null,
};

function summary(overrides: Partial<AgentSummary> = {}): AgentSummary {
  return {
    stats: { raised: 0, drafted: 0, posted: 0, dismissed: 0, rejected: 0, accept_rate: null, ...NO_OUTCOMES },
    misses: {},
    slug: "testing",
    name: "Testing",
    built_in: true,
    enabled: true,
    required: false,
    always_run: false,
    categories: ["tests"],
    when_relevant: "Behaviour changed.",
    model: null,
    version: 1,
    modified: false,
    rules: ["code changes and no test file does"],
    path_rules: [],
    extra_context: [],
    together_at: ["low", "medium"],
    ...overrides,
  };
}

function detail(overrides: Partial<AgentDetail> = {}): AgentDetail {
  return {
    ...summary(),
    prompt: "Look for tests.\nIgnore style.",
    default_prompt: "Look for tests.\nIgnore style.",
    versions: [{ version: 1, origin: "default", created_at: "2026-11-18T10:00:00+00:00", prompt: "Look for tests.\nIgnore style." }],
    ...overrides,
  };
}

const LIST: AgentList = {
  agents: [
    summary({ slug: "security", name: "Security", required: true, categories: ["security"], rules: [] }),
    summary({
      modified: true,
      version: 3,
      stats: {
        raised: 10,
        drafted: 6,
        posted: 4,
        dismissed: 2,
        rejected: 1,
        accept_rate: 0.75,
        addressed: 3,
        pushed_back: 1,
        address_rate: 0.75,
        dismissed_because: { wrong: 1 },
        cost_usd: 0.6,
        cost_per_addressed: 0.2,
      },
      misses: { tests: 2 },
    }),
    summary({ slug: "payments", name: "Payments", built_in: false, enabled: false, categories: ["correctness"], rules: [] }),
  ],
  misses: {},
  pr_agent: { installed: null, expected: "0.50.0" },
  template: "Look for:\n- (things)",
  models: ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"],
  default_model: "claude-sonnet-5-5",
  combined_model: "claude-sonnet-5-5",
  input_prices: { "claude-haiku-5-5": 0.1, "claude-sonnet-5-5": 2, "claude-opus-5-5": 4 },
  combines: true,
  categories: CATEGORIES,
};

const NO_TRIALS: TrialList = { trials: [], prs: [{ id: 3, label: "acme/shop#1 Sortable orders" }] };

const ITEM: TrialItem = {
  title: "SQL injection",
  category: "security",
  severity: "medium",
  path: "api.py",
  side: "RIGHT",
  start_line: 6,
  end_line: 6,
  anchored: true,
  why_it_matters: "",
};

const DONE_TRIAL: Trial = {
  id: 1,
  pr_id: 3,
  pr: "acme/shop#1 Sortable orders",
  status: "done",
  error: null,
  prompt: "x",
  result: {
    appeared: [{ ...ITEM, title: "Unbounded count", severity: "low", start_line: 11, end_line: 11 }],
    disappeared: [{ ...ITEM, title: "Token in config", path: "config.py", start_line: 1, end_line: 1 }],
    changed: [{ before: { ...ITEM, severity: "high" }, after: ITEM, differences: ["severity: high → medium"] }],
    unchanged: [],
    baseline_ran: true,
    baseline_version: 1,
    dropped: 0,
  },
  cost_usd: 0.021,
  created_at: "2026-11-18T12:00:00+00:00",
};

beforeEach(() => {
  vi.spyOn(agentsApi, "list").mockResolvedValue(LIST);
  vi.spyOn(agentsApi, "trials").mockResolvedValue(NO_TRIALS);
});

describe("Agents list", () => {
  it("shows each agent's headings, triggers, version and results", async () => {
    render(<Agents version={0} />);
    const testing = await screen.findByTestId("agent-row-testing");
    expect(testing).toHaveTextContent("Tests");
    expect(testing).toHaveTextContent("code changes and no test file does; triage");
    expect(testing).toHaveTextContent("v3edited");
    expect(testing).toHaveTextContent("10 raised · 75% kept · 2 dismissed · 1 rejected · 75% addressed · 2 missed");
    expect(screen.getByTestId("agent-row-security")).toHaveTextContent("always");
    expect(screen.getByTestId("agent-row-security")).toHaveTextContent("no findings yet");
    const payments = screen.getByTestId("agent-row-payments");
    expect(payments).toHaveTextContent("custom");
    expect(payments).toHaveTextContent("disabled");
  });

  it("marks an agent at work in a running analysis, linking to the PR", async () => {
    const user = userEvent.setup();
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    vi.spyOn(agentsApi, "list").mockResolvedValue({
      ...LIST,
      agents: [summary({ running_on: [{ pr_id: 4, run_id: 9, label: "acme/shop#12", title: "Faster search" }] })],
    });
    render(<Agents version={0} />);
    const link = await screen.findByRole("link", { name: "Running now acme/shop#12" });
    await user.click(link);
    expect(go).toHaveBeenCalledWith("/prs/4");
  });
});

describe("AgentPage", () => {
  it("saves an edited prompt as a new version and compares it with the default", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail());
    const save = vi.spyOn(agentsApi, "savePrompt").mockResolvedValue(detail({ version: 2 }));
    render(<AgentPage slug="testing" version={0} />);

    const editor = await screen.findByLabelText("Prompt");
    const button = screen.getByRole("button", { name: "Save as new version" });
    expect(button).toBeDisabled();
    await user.type(editor, "\nFlag sleeps.");
    await user.click(screen.getByLabelText("Compare with default"));
    const diff = screen.getByTestId("prompt-diff");
    expect(within(diff).getByText("+ Flag sleeps.")).toBeInTheDocument();
    await user.click(button);
    expect(save).toHaveBeenCalledWith("testing", "Look for tests.\nIgnore style.\nFlag sleeps.");
    expect(await screen.findByText("Saved as a new version.")).toBeInTheDocument();
  });

  it("resets an edited prompt and loads an old version into the editor", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "get").mockResolvedValue(
      detail({
        version: 2,
        modified: true,
        prompt: "Edited.",
        versions: [
          { version: 2, origin: "edited", created_at: "2026-11-18T11:00:00+00:00", prompt: "Edited." },
          { version: 1, origin: "default", created_at: "2026-11-18T10:00:00+00:00", prompt: "Original." },
        ],
      }),
    );
    const reset = vi.spyOn(agentsApi, "reset").mockResolvedValue(detail({ version: 3 }));
    render(<AgentPage slug="testing" version={0} />);
    await user.click(await screen.findByRole("button", { name: "v1" }));
    await user.click(screen.getByRole("button", { name: "Load v1 into the editor" }));
    expect(screen.getByLabelText("Prompt")).toHaveValue("Original.");
    await user.click(screen.getByRole("button", { name: "Reset to default" }));
    expect(reset).toHaveBeenCalledWith("testing");
  });

  it("changes settings: model, enabled", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail());
    const update = vi.spyOn(agentsApi, "update").mockResolvedValue(detail());
    render(<AgentPage slug="testing" version={0} />);
    await user.selectOptions(await screen.findByLabelText("Model"), "claude-opus-5-5");
    // What the choice means: asked together it runs on the combined model; alone it pays more.
    expect(screen.getByTestId("model-note")).toHaveTextContent(
      "At low and medium effort this agent is asked together with others on claude-sonnet-5-5",
    );
    expect(screen.getByTestId("model-note")).toHaveTextContent("its tokens cost 2× as much");
    await user.click(screen.getByLabelText(/Enabled/));
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    expect(update).toHaveBeenCalledWith("testing", { model: "claude-opus-5-5", enabled: false });
    expect(await screen.findByText("Saved. The next analysis uses it.")).toBeInTheDocument();
  });

  it("says when agents have a model of their own and puts them all back on the default", async () => {
    const user = userEvent.setup();
    const own: AgentList = {
      ...LIST,
      agents: [summary({ slug: "security", name: "Security", model: "claude-opus-5-5" }), summary()],
    };
    vi.spyOn(agentsApi, "list").mockResolvedValueOnce(own).mockResolvedValue(LIST);
    const clear = vi.spyOn(agentsApi, "clearModels").mockResolvedValue({ cleared: 1 });
    render(<Agents version={0} />);
    const notice = await screen.findByTestId("own-models");
    expect(notice).toHaveTextContent("One agent has a model of its own.");
    await user.click(within(notice).getByRole("button", { name: "Use claude-sonnet-5-5 for all agents" }));
    expect(clear).toHaveBeenCalled();
    expect(await screen.findByText("1 agent now uses claude-sonnet-5-5.")).toBeInTheDocument();
    expect(screen.queryByTestId("own-models")).not.toBeInTheDocument();
  });

  it("does not let a required agent be disabled", async () => {
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail({ slug: "security", name: "Security", required: true }));
    render(<AgentPage slug="security" version={0} />);
    expect(await screen.findByLabelText(/Enabled/)).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Delete agent" })).toBeNull();
  });

  it("edits and deletes a custom agent", async () => {
    const user = userEvent.setup();
    const custom = detail({ slug: "payments", name: "Payments", built_in: false, default_prompt: null, path_rules: ["pay/"] });
    vi.spyOn(agentsApi, "get").mockResolvedValue(custom);
    const update = vi.spyOn(agentsApi, "update").mockResolvedValue(custom);
    const remove = vi.spyOn(agentsApi, "remove").mockResolvedValue({});
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<AgentPage slug="payments" version={0} />);
    expect(await screen.findByLabelText("Path rules")).toHaveValue("pay/");
    expect(screen.queryByRole("button", { name: "Reset to default" })).toBeNull();
    await user.click(screen.getByLabelText("Security risks"));
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    expect(update).toHaveBeenCalledWith("payments", { categories: ["tests", "security"] });
    await user.click(screen.getByRole("button", { name: "Delete agent" }));
    expect(remove).toHaveBeenCalledWith("payments");
    await vi.waitFor(() => {
      expect(go).toHaveBeenCalledWith("/agents");
    });
  });

  it("shows the agent's results and misses", async () => {
    vi.spyOn(agentsApi, "get").mockResolvedValue(
      detail({
        stats: {
          raised: 4,
          drafted: 1,
          posted: 1,
          dismissed: 3,
          rejected: 0,
          accept_rate: 0.25,
          addressed: 1,
          pushed_back: 1,
          address_rate: 0.5,
          dismissed_because: { wrong: 2, style: 1 },
          cost_usd: 0.3,
          cost_per_addressed: 0.3,
        },
        misses: { tests: 2 },
      }),
    );
    render(<AgentPage slug="testing" version={0} />);
    const stats = await screen.findByTestId("agent-stats");
    expect(stats).toHaveTextContent("Kept1 (25%), 1 posted");
    expect(stats).toHaveTextContent("Missed2 under Tests");
    expect(screen.getByTestId("agent-addressed")).toHaveTextContent("1 (50%), 1 pushed back");
    expect(stats).toHaveTextContent("Cost per addressed comment$0.300");
    expect(stats).toHaveTextContent("Dismissed3 (2 wrong, 1 style)");
  });

  it("tries the editor's text on a past PR and shows what changed", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail());
    const trials = vi
      .spyOn(agentsApi, "trials")
      .mockResolvedValueOnce(NO_TRIALS)
      .mockResolvedValue({ ...NO_TRIALS, trials: [{ ...DONE_TRIAL, status: "running", result: {} }] });
    const start = vi.spyOn(agentsApi, "startTrial").mockResolvedValue({ ...DONE_TRIAL, status: "queued", result: {} });
    const { rerender } = render(<AgentPage slug="testing" version={0} />);
    await user.type(await screen.findByLabelText("Prompt"), "\nRate lower.");
    expect(screen.getByLabelText("Past PR")).toHaveValue("3");
    await user.click(screen.getByRole("button", { name: "Try this text" }));
    expect(start).toHaveBeenCalledWith("testing", 3, "Look for tests.\nIgnore style.\nRate lower.");
    expect(await screen.findByText("Running on acme/shop#1 Sortable orders…")).toBeInTheDocument();

    // The server says it finished; the page refetches on the change event.
    trials.mockResolvedValue({ ...NO_TRIALS, trials: [DONE_TRIAL] });
    rerender(<AgentPage slug="testing" version={1} />);
    const result = await screen.findByTestId("trial-result");
    expect(result).toHaveTextContent("compared with version 1 in its last assessment");
    expect(result).toHaveTextContent("Appeared (1)[low] Unbounded count — api.py:11");
    expect(result).toHaveTextContent("Disappeared (1)[medium] Token in config — config.py:1");
    expect(result).toHaveTextContent("Changed (1)[medium] SQL injection — api.py:6 (severity: high → medium)");
  });

  it("shows a failed trial and a refused start", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail());
    vi.spyOn(agentsApi, "trials").mockResolvedValue({
      ...NO_TRIALS,
      trials: [{ ...DONE_TRIAL, status: "failed", error: "the model declined", result: {} }, DONE_TRIAL],
    });
    vi.spyOn(agentsApi, "startTrial").mockRejectedValue(new Error("That PR has no finished assessment to compare with."));
    render(<AgentPage slug="testing" version={0} />);
    expect(await screen.findByText("The trial failed: the model declined")).toBeInTheDocument();
    expect(screen.getByText("Earlier trials (1)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try this text" }));
    expect(await screen.findByText("That PR has no finished assessment to compare with.")).toBeInTheDocument();
  });

  it("labels PR-Agent's prompt as extra instructions and says how to install it", async () => {
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail({ slug: "pr-agent", name: "PR-Agent baseline" }));
    const { unmount } = render(<AgentPage slug="pr-agent" version={0} />);
    expect(await screen.findByText("Extra instructions for PR-Agent")).toBeInTheDocument();
    expect(screen.getByTestId("pr-agent-status")).toHaveTextContent("uv run assay pr-agent install");
    unmount();
    vi.spyOn(agentsApi, "list").mockResolvedValue({ ...LIST, pr_agent: { installed: "0.49.0", expected: "0.50.0" } });
    render(<AgentPage slug="pr-agent" version={1} />);
    expect(await screen.findByTestId("pr-agent-status")).toHaveTextContent(
      "PR-Agent 0.49.0 is installed (the app expects 0.50.0).",
    );
  });

  it("shows a missing agent", async () => {
    vi.spyOn(agentsApi, "get").mockRejectedValue(new Error("agent not found"));
    render(<AgentPage slug="gone" version={0} />);
    expect(await screen.findByText("agent not found")).toBeInTheDocument();
  });
});

describe("NewAgentPage", () => {
  it("starts from the template and creates the agent", async () => {
    const user = userEvent.setup();
    const create = vi.spyOn(agentsApi, "create").mockResolvedValue(detail({ slug: "payments" }));
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<NewAgentPage />);
    expect(await screen.findByLabelText("Prompt")).toHaveValue("Look for:\n- (things)");
    const button = screen.getByRole("button", { name: "Create agent" });
    expect(button).toBeDisabled();
    await user.type(screen.getByLabelText("Name"), "Payments");
    await user.click(screen.getByLabelText("Correctness"));
    await user.type(screen.getByLabelText("Path rules"), "pay/");
    await user.click(button);
    expect(create).toHaveBeenCalledWith({
      name: "Payments",
      when_relevant: "",
      categories: ["correctness"],
      prompt: "Look for:\n- (things)",
      path_rules: ["pay/"],
      always_run: false,
    });
    await vi.waitFor(() => {
      expect(go).toHaveBeenCalledWith("/agents/payments");
    });
  });

  it("shows why the server refused", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "create").mockRejectedValue(new Error("Path rule '(' is not valid."));
    render(<NewAgentPage />);
    await user.type(await screen.findByLabelText("Name"), "X");
    await user.click(screen.getByLabelText("Tests"));
    await user.click(screen.getByRole("button", { name: "Create agent" }));
    expect(await screen.findByText("Path rule '(' is not valid.")).toBeInTheDocument();
  });
});
