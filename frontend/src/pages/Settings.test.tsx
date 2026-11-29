import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { chatApi, contextApi, spendingApi } from "../api";
import { ChatPanel } from "../components/ChatPanel";
import type { Note, RepoDetail } from "../types";
import { RepoSettings, Settings } from "./Settings";

const LEVEL = { min_severity: "nit", min_confidence: "speculative", draft_nits: true } as const;

const note: Note = { id: 4, repo_id: 7, text: "Orders are archived, never deleted.", origin: "chat", updated_at: "" };

const REPO: RepoDetail = {
  id: 7,
  full_name: "acme/shop",
  instructions: "",
  strictness: "strict",
  strictness_levels: [
    { ...LEVEL, name: "strict", label: "Strict", description: "Everything." },
    { ...LEVEL, name: "relaxed", label: "Relaxed", description: "Medium and above.", min_severity: "medium" },
  ],
  checklists: true,
  test_files: false,
  effort: "medium",
  effort_levels: [
    { name: "low", label: "Low", description: "One pass per reviewer, no plan." },
    { name: "medium", label: "Medium", description: "Security and correctness look twice." },
    { name: "high", label: "High", description: "Every reviewer looks twice. Costs the most." },
    { name: "auto", label: "Auto", description: "Chosen for each PR." },
  ],
  own: { strictness: null, effort: "medium", checklists: null, test_files: null },
  defaults: { instructions: "", strictness: "strict", effort: "auto", checklists: true, test_files: false },
  notes: [note],
};

describe("Settings", () => {
  it("adds, edits and deletes workspace notes and lists repositories", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "workspaceNotes").mockResolvedValue([{ ...note, repo_id: null, origin: "written" }]);
    vi.spyOn(contextApi, "repos").mockResolvedValue([
      { id: 7, full_name: "acme/shop", has_instructions: true, note_count: 1, pr_count: 2 },
    ]);
    const add = vi.spyOn(contextApi, "addNote").mockResolvedValue(note);
    const edit = vi.spyOn(contextApi, "editNote").mockResolvedValue(note);
    const remove = vi.spyOn(contextApi, "deleteNote").mockResolvedValue({});
    render(<Settings version={0} />);

    await user.click(screen.getByRole("tab", { name: "Repositories" }));
    expect(await screen.findByText("2 PRs · 1 note · has instructions")).toBeVisible();

    await user.click(screen.getByRole("tab", { name: "Reviews" }));
    expect(await screen.findByText("Orders are archived, never deleted.")).toBeVisible();

    await user.type(screen.getByLabelText("New note"), "All money is in cents.");
    await user.click(screen.getByRole("button", { name: "Add note" }));
    expect(add).toHaveBeenCalledWith(null, "All money is in cents.");

    await user.click(screen.getByRole("button", { name: "Edit" }));
    await user.clear(screen.getByLabelText("Note text"));
    await user.type(screen.getByLabelText("Note text"), "Orders are archived.");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(edit).toHaveBeenCalledWith(4, "Orders are archived.");

    await user.click(await screen.findByRole("button", { name: "Delete" }));
    expect(remove).toHaveBeenCalledWith(4);
  });

  it("opens the tab the URL names and keeps the choice in the URL", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "workspaceNotes").mockResolvedValue([]);
    vi.spyOn(contextApi, "repos").mockResolvedValue([]);
    window.history.replaceState(null, "", "/settings#probing");
    render(<Settings version={0} />);
    expect(screen.getByRole("tab", { name: "Probing" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("heading", { name: "Probing" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Appearance" })).toBeNull();

    await user.click(screen.getByRole("tab", { name: "Credentials" }));
    expect(window.location.hash).toBe("#credentials");
    expect(screen.getByRole("tabpanel", { name: "Credentials" })).toBeVisible();

    await user.click(screen.getByRole("tab", { name: "General" }));
    expect(window.location.hash).toBe("");
    window.history.replaceState(null, "", "/");
  });

  it("saves the spending limits", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "workspaceNotes").mockResolvedValue([]);
    vi.spyOn(contextApi, "repos").mockResolvedValue([]);
    vi.spyOn(spendingApi, "get").mockResolvedValue({ cap_usd: 3, ask_above_usd: 1 });
    const save = vi.spyOn(spendingApi, "save").mockResolvedValue({ cap_usd: 5, ask_above_usd: 1 });
    render(<Settings version={0} />);
    const cap = await screen.findByLabelText("Cap per analysis");
    expect(cap).toHaveValue(3);
    await user.clear(cap);
    await user.type(cap, "5");
    await user.click(screen.getByRole("button", { name: "Save spending limits" }));
    expect(save).toHaveBeenCalledWith({ cap_usd: 5, ask_above_usd: 1 });
    expect(await screen.findByText("Saved. New analyses use it.")).toBeInTheDocument();
  });

  it("saves repository instructions", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "repo").mockResolvedValue(REPO);
    const save = vi.spyOn(contextApi, "setInstructions").mockResolvedValue({});
    render(<RepoSettings repoId={7} version={0} />);
    expect(await screen.findByRole("heading", { name: "acme/shop" })).toBeInTheDocument();
    expect(screen.getByText("saved from chat")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Save instructions" });
    expect(button).toBeDisabled();
    await user.type(screen.getByLabelText("Review instructions"), "Flag raw SQL.");
    await user.click(button);
    expect(save).toHaveBeenCalledWith(7, "Flag raw SQL.");
    expect(await screen.findByText("Saved. The next analysis uses it.")).toBeInTheDocument();
  });

  it("changes the repository's strictness", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "repo").mockResolvedValue(REPO);
    const set = vi.spyOn(contextApi, "setStrictness").mockResolvedValue({});
    render(<RepoSettings repoId={7} version={0} />);
    const group = await screen.findByRole("radiogroup", { name: "Strictness" });
    // Not chosen for the repository: it follows the default, which the option names.
    expect(within(group).getByRole("radio", { name: /Use default \(Strict\)/ })).toBeChecked();
    expect(within(group).getByRole("radio", { name: /^Strict/ })).not.toBeChecked();
    await user.click(within(group).getByRole("radio", { name: /Relaxed/ }));
    expect(set).toHaveBeenCalledWith(7, "relaxed");
  });

  it("shows the instructions every repository gets above the repository's own", async () => {
    vi.spyOn(contextApi, "repo").mockResolvedValue({
      ...REPO,
      defaults: { ...REPO.defaults, instructions: "Flag raw SQL." },
    });
    render(<RepoSettings repoId={7} version={0} />);
    expect(await screen.findByText("For every repository (Settings > Reviews)")).toBeVisible();
    expect(screen.getByText("Flag raw SQL.")).toBeVisible();
  });

  it("turns the language checklists off for the repository", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "repo").mockResolvedValue(REPO);
    const set = vi.spyOn(contextApi, "setChecklists").mockResolvedValue({});
    render(<RepoSettings repoId={7} version={0} />);
    const group = await screen.findByRole("radiogroup", { name: "Use language checklists" });
    expect(within(group).getByRole("radio", { name: "Use default (on)" })).toBeChecked();
    await user.click(within(group).getByRole("radio", { name: "Off" }));
    expect(set).toHaveBeenCalledWith(7, false);
  });

  it("turns reviewing test files on for the repository", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "repo").mockResolvedValue({ ...REPO, own: { ...REPO.own, test_files: false } });
    const set = vi.spyOn(contextApi, "setTestFiles").mockResolvedValue({});
    render(<RepoSettings repoId={7} version={0} />);
    const group = await screen.findByRole("radiogroup", { name: "Review test and spec files" });
    // Turned off for this repository, not left to the default.
    expect(within(group).getByRole("radio", { name: "Off" })).toBeChecked();
    expect(within(group).getByRole("radio", { name: "Use default (off)" })).not.toBeChecked();
    await user.click(within(group).getByRole("radio", { name: "On" }));
    expect(set).toHaveBeenCalledWith(7, true);
    await user.click(within(group).getByRole("radio", { name: "Use default (off)" }));
    expect(set).toHaveBeenCalledWith(7, "default");
  });

  it("sets the review effort for the repository", async () => {
    const user = userEvent.setup();
    vi.spyOn(contextApi, "repo").mockResolvedValue(REPO);
    const set = vi.spyOn(contextApi, "setEffort").mockResolvedValue({});
    render(<RepoSettings repoId={7} version={0} />);
    const group = await screen.findByRole("radiogroup", { name: "Review effort" });
    expect(within(group).getByRole("radio", { name: /Medium/ })).toBeChecked();
    expect(within(group).getByText("Every reviewer looks twice. Costs the most.")).toBeVisible();
    expect(screen.getByText(/Higher effort finds more on large PRs and costs more/)).toBeVisible();
    await user.click(within(group).getByRole("radio", { name: /High/ }));
    expect(set).toHaveBeenCalledWith(7, "high");
    await user.click(within(group).getByRole("radio", { name: /^Auto/ }));
    expect(set).toHaveBeenCalledWith(7, "auto");
    // Back to the default, which is Auto here.
    await user.click(within(group).getByRole("radio", { name: /Use default \(Auto\)/ }));
    expect(set).toHaveBeenCalledWith(7, "default");
  });
});

describe("Remember this", () => {
  it("saves an edited answer as a note for the repository", async () => {
    const user = userEvent.setup();
    vi.spyOn(chatApi, "get").mockResolvedValue({
      conversation_id: 1,
      pending: false,
      error: null,
      stale: false,
      items: [{ kind: "answer", text: "Orders are soft-deleted." }],
    });
    const add = vi.spyOn(contextApi, "addNote").mockResolvedValue(note);
    render(
      <ChatPanel
        prId={1}
        repoId={7}
        repoName="acme/shop"
        version={0}
        diffPaths={new Set()}
        context={null}
        onClearContext={vi.fn()}
        onOpenCitation={vi.fn()}
      />,
    );
    await user.click(await screen.findByRole("button", { name: "Remember this" }));
    const box = screen.getByLabelText("Note to remember");
    expect(box).toHaveValue("Orders are soft-deleted.");
    await user.clear(box);
    await user.type(box, "Orders are never hard-deleted.");
    await user.click(screen.getByRole("button", { name: "Save note" }));
    expect(add).toHaveBeenCalledWith(7, "Orders are never hard-deleted.", "chat");
    expect(await screen.findByText("Saved to acme/shop notes.")).toBeInTheDocument();
  });
});
