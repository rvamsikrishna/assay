import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { agentsApi, contextApi } from "../api";
import * as hooks from "../lib/hooks";
import type { AgentDetail, AgentList, AgentSummary } from "../types";
import { AgentPage, Agents, NewAgentPage } from "./Agents";

const CATEGORIES = { security: "Security risks", tests: "Tests", correctness: "Correctness" };

function summary(overrides: Partial<AgentSummary> = {}): AgentSummary {
  return {
    stats: { raised: 0, drafted: 0, posted: 0, dismissed: 0, rejected: 0, accept_rate: null },
    misses: {},
    slug: "testing",
    name: "Testing",
    built_in: true,
    enabled: true,
    required: false,
    always_run: false,
    categories: ["tests"],
    when_relevant: "Behaviour changed.",
    repo_ids: [],
    model: null,
    version: 1,
    modified: false,
    rules: ["code changes and no test file does"],
    path_rules: [],
    extra_context: [],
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
      repo_ids: [7],
      stats: { raised: 10, drafted: 6, posted: 4, dismissed: 2, rejected: 1, accept_rate: 0.75 },
      misses: { tests: 2 },
    }),
    summary({ slug: "payments", name: "Payments", built_in: false, enabled: false, categories: ["correctness"], rules: [] }),
  ],
  misses: {},
  template: "Look for:\n- (things)",
  models: ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"],
  default_model: "claude-sonnet-5-5",
  categories: CATEGORIES,
};

beforeEach(() => {
  vi.spyOn(agentsApi, "list").mockResolvedValue(LIST);
  vi.spyOn(contextApi, "repos").mockResolvedValue([
    { id: 7, full_name: "acme/shop", has_instructions: false, note_count: 0, pr_count: 1 },
  ]);
});

describe("Agents list", () => {
  it("shows each agent's headings, triggers, version and scope", async () => {
    render(<Agents version={0} />);
    const testing = await screen.findByTestId("agent-row-testing");
    expect(testing).toHaveTextContent("Tests");
    expect(testing).toHaveTextContent("code changes and no test file does; triage");
    expect(testing).toHaveTextContent("v3edited");
    expect(await within(testing).findByText("acme/shop")).toBeInTheDocument();
    expect(testing).toHaveTextContent("10 raised · 75% kept · 2 dismissed · 1 rejected · 2 missed");
    expect(screen.getByTestId("agent-row-security")).toHaveTextContent("always");
    expect(screen.getByTestId("agent-row-security")).toHaveTextContent("no findings yet");
    const payments = screen.getByTestId("agent-row-payments");
    expect(payments).toHaveTextContent("custom");
    expect(payments).toHaveTextContent("disabled");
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

  it("changes settings: scope, model, enabled", async () => {
    const user = userEvent.setup();
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail());
    const update = vi.spyOn(agentsApi, "update").mockResolvedValue(detail());
    render(<AgentPage slug="testing" version={0} />);
    await user.click(await screen.findByLabelText("acme/shop"));
    await user.selectOptions(screen.getByLabelText("Model"), "claude-opus-5-5");
    await user.click(screen.getByLabelText(/Enabled/));
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    expect(update).toHaveBeenCalledWith("testing", { repo_ids: [7], model: "claude-opus-5-5", enabled: false });
    expect(await screen.findByText("Saved. The next analysis uses it.")).toBeInTheDocument();
  });

  it("does not let a required agent be disabled or scoped", async () => {
    vi.spyOn(agentsApi, "get").mockResolvedValue(detail({ slug: "security", name: "Security", required: true }));
    render(<AgentPage slug="security" version={0} />);
    expect(await screen.findByLabelText(/Enabled/)).toBeDisabled();
    expect(screen.queryByLabelText("acme/shop")).toBeNull();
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
        stats: { raised: 4, drafted: 1, posted: 1, dismissed: 3, rejected: 0, accept_rate: 0.25 },
        misses: { tests: 2 },
      }),
    );
    render(<AgentPage slug="testing" version={0} />);
    const stats = await screen.findByTestId("agent-stats");
    expect(stats).toHaveTextContent("Kept1 (25%), 1 posted");
    expect(stats).toHaveTextContent("Missed2 under Tests");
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
      repo_ids: [],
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
