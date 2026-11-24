import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, updatesApi } from "../api";
import * as hooks from "../lib/hooks";
import { makeDetail, makeUpdate } from "../test-fixtures";
import type { PrSummary, RunView } from "../types";
import { localToday } from "../lib/prList";
import { Dashboard } from "./Dashboard";

const base: PrSummary = { ...makeDetail().pr, run: makeDetail().done_run };

function row(overrides: Partial<PrSummary>): PrSummary {
  return { ...base, ...overrides };
}

function run(overrides: Partial<RunView>): RunView {
  const done = makeDetail().done_run;
  if (done === null) throw new Error("fixture has no run");
  return { ...done, ...overrides };
}

describe("Dashboard", () => {
  beforeEach(() => {
    vi.spyOn(updatesApi, "get").mockResolvedValue({ poll_minutes: 5 });
    sessionStorage.clear();
  });

  it("marks PRs that changed since their analysis, and ones that could not be checked", async () => {
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Pushed", update: makeUpdate() }),
      row({ id: 2, title: "Rewritten", update: makeUpdate({ kind: "force_push" }) }),
      row({ id: 3, title: "Broken", check_error: "GitHub 404 on /repos/acme/shop/pulls/3" }),
    ]);
    render(<Dashboard version={0} />);
    expect(await screen.findByText("2 new commits")).toHaveAttribute(
      "title",
      "1 file(s) in the PR change differently since the analysis",
    );
    expect(screen.getByText("Force-pushed")).toBeInTheDocument();
    expect(screen.getByText("check failed")).toHaveAttribute("title", "GitHub 404 on /repos/acme/shop/pulls/3");
  });

  it("checks for new commits now and sets how often to check", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, checked_at: "2026-11-19T10:00:00+00:00" }),
      row({ id: 2, checked_at: "2026-11-19T11:00:00+00:00" }),
      row({ id: 3, checked_at: null }),
    ]);
    const checkAll = vi.spyOn(api, "checkAll").mockResolvedValue({ job_id: 4 });
    const save = vi.spyOn(updatesApi, "save").mockResolvedValue({ poll_minutes: 15 });
    render(<Dashboard version={0} />);
    const latest = new Date("2026-11-19T11:00:00+00:00").toLocaleTimeString();
    expect(await screen.findByText(`Last checked ${latest}`)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Check for new commits" }));
    expect(checkAll).toHaveBeenCalledOnce();
    expect(await screen.findByText(/Checking…/)).toBeInTheDocument();
    const every = screen.getByLabelText("Check for new commits automatically");
    await vi.waitFor(() => {
      expect(every).toHaveValue("5");
    });
    await user.selectOptions(every, "15");
    expect(save).toHaveBeenCalledWith({ poll_minutes: 15 });
  });

  it("shows a poll interval that is not one of the choices, and a failed check", async () => {
    const user = userEvent.setup();
    vi.spyOn(updatesApi, "get").mockResolvedValue({ poll_minutes: 7 });
    vi.spyOn(api, "listPrs").mockResolvedValue([row({ id: 1 })]);
    vi.spyOn(api, "checkAll").mockRejectedValue(new Error("offline"));
    render(<Dashboard version={0} />);
    expect(await screen.findByRole("option", { name: "every 7 min" })).toBeInTheDocument();
    expect(screen.getByText("Not checked yet")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Check for new commits" }));
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });

  it("lists PRs to review, riskiest first, and filters them", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Low risk", risk_score: 5 }),
      row({ id: 2, title: "High risk", repo: "acme/web", risk_score: 80 }),
      row({ id: 3, title: "Already posted", my_status: "posted" }),
    ]);
    render(<Dashboard version={0} />);
    // The PR links in the table, not the "Next up" strip above it.
    const titles = async () =>
      within(await screen.findByRole("table", { name: "Pull requests" }))
        .getAllByRole("link")
        .filter((a) => a.classList.contains("pr-link"))
        .map((a) => a.textContent);
    expect(await titles()).toEqual(["High risk", "Low risk"]);

    await user.type(screen.getByLabelText("Filter"), "web");
    expect(await titles()).toEqual(["High risk"]);
    await user.clear(screen.getByLabelText("Filter"));

    await user.selectOptions(screen.getByLabelText("Show"), "done");
    expect(await titles()).toEqual(["Already posted"]);
  });

  it("keeps the filters and sort after leaving the page and coming back", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([row({ id: 1, title: "Already posted", my_status: "posted" })]);
    const { unmount } = render(<Dashboard version={0} />);
    await user.selectOptions(await screen.findByLabelText("Show"), "done");
    await user.click(screen.getByRole("button", { name: "Pull request" }));
    unmount();

    render(<Dashboard version={0} />);
    expect(await screen.findByLabelText("Show")).toHaveValue("done");
    expect(screen.getByRole("button", { name: "Pull request ↓" })).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText("Already posted")).toBeInTheDocument();
  });

  it("links each PR to GitHub", async () => {
    vi.spyOn(api, "listPrs").mockResolvedValue([row({ id: 1, repo: "acme/shop", number: 7, url: "https://github.com/acme/shop/pull/7" })]);
    render(<Dashboard version={0} />);
    const table = await screen.findByRole("table", { name: "Pull requests" });
    const link = within(table).getByRole("link", { name: "acme/shop#7" });
    expect(link).toHaveAttribute("href", "https://github.com/acme/shop/pull/7");
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("links each severity count to the first finding of it", async () => {
    const user = userEvent.setup();
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    vi.spyOn(api, "listPrs").mockResolvedValue([row({ id: 4, severity_counts: { critical: 1, medium: 3 } })]);
    render(<Dashboard version={0} />);
    const table = await screen.findByRole("table", { name: "Pull requests" });
    const medium = within(table).getByRole("link", { name: "3 medium findings: open the first" });
    expect(medium).toHaveAttribute("href", "/prs/4?severity=medium");
    await user.click(within(table).getByRole("link", { name: "1 critical finding: open it" }));
    expect(go).toHaveBeenCalledWith("/prs/4?severity=critical");
  });

  it("shows your priority and review-by date without editing controls", async () => {
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Late", priority: "urgent", due_on: "2020-01-01" }),
      row({ id: 2, title: "Today", priority: "normal", due_on: localToday() }),
    ]);
    render(<Dashboard version={0} />);
    const table = await screen.findByRole("table", { name: "Pull requests" });
    expect(within(table).getByText("Urgent")).toHaveClass("priority-urgent");
    expect(within(table).getByText(/^overdue since/)).toHaveClass("due-overdue");
    expect(within(table).getByText("due today")).toHaveClass("due-today");
    expect(within(table).queryByRole("combobox", { name: /Priority/ })).toBeNull();
    expect(table.querySelector('input[type="date"]')).toBeNull();
  });

  it("sorts by priority from its column header", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Risky", risk_score: 90, priority: "low" }),
      row({ id: 2, title: "Wanted", risk_score: 10, priority: "urgent" }),
    ]);
    render(<Dashboard version={0} />);
    const titles = async () =>
      within(await screen.findByRole("table", { name: "Pull requests" }))
        .getAllByRole("link")
        .filter((a) => a.classList.contains("pr-link"))
        .map((a) => a.textContent);
    expect(await titles()).toEqual(["Risky", "Wanted"]);
    await user.click(screen.getByRole("button", { name: "Priority" }));
    expect(await titles()).toEqual(["Wanted", "Risky"]);
    expect(screen.getByText(/Sorted by your priority/)).toBeInTheDocument();
  });

  it("shows tags as pills that filter the list, and a tag filter", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Styles", tags: ["frontend"] }),
      row({ id: 2, title: "Merge", tags: ["back merge", "backend"] }),
      row({ id: 3, title: "Untagged", tags: [] }),
    ]);
    render(<Dashboard version={0} />);
    const titles = async () =>
      within(await screen.findByRole("table", { name: "Pull requests" }))
        .getAllByRole("link")
        .filter((a) => a.classList.contains("pr-link"))
        .map((a) => a.textContent);
    expect(await titles()).toHaveLength(3);
    const filter = screen.getByLabelText("Tag");
    expect([...filter.querySelectorAll("option")].map((o) => o.textContent)).toEqual([
      "Any tag",
      "back merge",
      "backend",
      "frontend",
    ]);
    await user.click(screen.getByRole("button", { name: "frontend" }));
    expect(await titles()).toEqual(["Styles"]);
    expect(filter).toHaveValue("frontend");
    await user.selectOptions(filter, "");
    expect(await titles()).toHaveLength(3);
  });

  it("filters by repository owner once there is more than one", async () => {
    const user = userEvent.setup();
    const list = vi.spyOn(api, "listPrs").mockResolvedValue([row({ id: 1, title: "Only", repo: "acme/shop" })]);
    const { unmount } = render(<Dashboard version={0} />);
    await screen.findByRole("table", { name: "Pull requests" });
    expect(screen.queryByLabelText("Owner")).not.toBeInTheDocument();
    unmount();

    list.mockResolvedValue([
      row({ id: 1, title: "Shop", repo: "acme/shop" }),
      row({ id: 2, title: "Site", repo: "acme/site", verdict: "safe" }),
      row({ id: 3, title: "Tools", repo: "rvamsikrishna/tools" }),
    ]);
    render(<Dashboard version={0} />);
    const table = await screen.findByRole("table", { name: "Pull requests" });
    const filter = screen.getByLabelText("Owner");
    expect([...filter.querySelectorAll("option")].map((o) => o.textContent)).toEqual([
      "Any owner",
      "acme (2)",
      "rvamsikrishna (1)",
    ]);
    await user.selectOptions(filter, "acme");
    expect(within(table).queryByText("Tools")).not.toBeInTheDocument();
    expect(within(table).getByText("Shop")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Verdict"), "safe");
    expect([...filter.querySelectorAll("option")].map((o) => o.textContent)).toEqual([
      "Any owner",
      "acme (1)",
      "rvamsikrishna (0)",
    ]);
  });

  it("filters by PR state from a list with a count for each", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Ready", state: "open" }),
      row({ id: 2, title: "Sketch", state: "open", draft: true }),
      row({ id: 3, title: "Shipped", state: "merged" }),
    ]);
    render(<Dashboard version={0} />);
    const table = await screen.findByRole("table", { name: "Pull requests" });
    expect(within(table).queryByText("Shipped")).not.toBeInTheDocument();

    const state = screen.getByRole("button", { name: "PR state: Open 2" });
    await user.click(state);
    const choices = screen.getByRole("listbox", { name: "PR state" });
    expect(within(choices).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Open 2",
      "Drafts 1",
      "Merged 1",
      "Closed 0",
      "Any state 3",
    ]);
    expect(within(choices).getByRole("option", { name: "Open 2" })).toHaveAttribute("aria-selected", "true");
    await user.click(within(choices).getByRole("option", { name: "Merged 1" }));
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(state).toHaveAccessibleName("PR state: Merged 1");
    expect(within(table).getByText("Shipped")).toBeInTheDocument();
    expect(within(table).queryByText("Ready")).not.toBeInTheDocument();
  });

  it("works the state list from the keyboard without setting off the page's shortcuts", async () => {
    const user = userEvent.setup();
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Ready", state: "open" }),
      row({ id: 2, title: "Sketch", state: "open", draft: true }),
    ]);
    render(<Dashboard version={0} />);
    const table = await screen.findByRole("table", { name: "Pull requests" });
    const state = screen.getByRole("button", { name: /^PR state:/ });
    state.focus();
    await user.keyboard("{Enter}");
    const choices = screen.getByRole("listbox", { name: "PR state" });
    expect(choices).toHaveFocus();
    await user.keyboard("j{ArrowDown}");
    expect(choices).toHaveAttribute("aria-activedescendant", within(choices).getByRole("option", { name: "Drafts 1" }).id);
    await user.keyboard("{Enter}");
    expect(state).toHaveFocus();
    expect(state).toHaveAccessibleName("PR state: Drafts 1");
    expect(within(table).queryByText("Ready")).not.toBeInTheDocument();
    expect(go).not.toHaveBeenCalled();

    await user.keyboard("{ArrowDown}{Escape}");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(state).toHaveFocus();
    await user.click(state);
    await user.click(document.body);
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("explains an empty list caused by filters", async () => {
    vi.spyOn(api, "listPrs").mockResolvedValue([row({ my_status: "ignored" })]);
    render(<Dashboard version={0} />);
    expect(await screen.findByText("No pull requests match (1 hidden by filters).")).toBeInTheDocument();
  });

  it("shows queue position and progress", async () => {
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, title: "Waiting", risk_score: null, run: run({ status: "queued", stage: "" }), queue_position: 2 }),
      row({
        id: 2,
        title: "Working",
        risk_score: null,
        run: run({
          status: "running",
          stage: "triage",
          stages: [{ name: "review", state: "running", started_at: null, finished_at: null }],
          progress: { agents_done: 3, agents_total: 6, verify_done: 0, verify_total: 0 },
        }),
      }),
      row({ id: 3, title: "Starting", risk_score: null, run: run({ status: "running", stage: "" }) }),
    ]);
    render(<Dashboard version={0} />);
    expect(await screen.findByText("Queued (#2)")).toBeInTheDocument();
    expect(screen.getByText("Reviewing: 3 of 6 agents done…")).toBeInTheDocument();
    // Without stage times, from the last stage that finished.
    expect(screen.getByText("Fetching the PR…")).toBeInTheDocument();
  });

  it("retries a failed analysis", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 7, run: run({ status: "failed", error: "GitHubNotFoundError: Not Found" }) }),
    ]);
    const analyse = vi.spyOn(api, "analyse").mockResolvedValue({ run_id: 9 });
    render(<Dashboard version={0} />);
    expect(await screen.findByText(/GitHubNotFoundError/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(analyse).toHaveBeenCalledWith(7);
  });

  it("sets your status, but not the ones only posting sets", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([row({ id: 4, number: 4 })]);
    const setStatus = vi.spyOn(api, "setStatus").mockResolvedValue({});
    render(<Dashboard version={0} />);
    await user.selectOptions(await screen.findByLabelText("Your review of acme/shop#4"), "ignored");
    expect(setStatus).toHaveBeenCalledWith(4, "ignored");
  });

  it("shows where your review stands as a labelled pill", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({ id: 1, number: 1, my_status: "analysed" }),
      row({ id: 2, number: 2, my_status: "changes_requested" }),
      row({ id: 3, number: 3, my_status: "posted" }),
    ]);
    render(<Dashboard version={0} />);
    await user.selectOptions(await screen.findByLabelText("Show"), "all");
    const table = await screen.findByRole("table", { name: "Pull requests" });
    // Settable: a pill around a dropdown, with readable option names.
    const ready = within(table).getByLabelText("Your review of acme/shop#1");
    expect(ready.closest(".my-status")).toHaveClass("tone-neutral", "is-settable");
    expect(within(ready).getByRole("option", { name: "Ready to review" })).toBeInTheDocument();
    // Set by posting: a plain pill, no dropdown.
    expect(within(table).getByText("Changes requested").closest(".my-status")).toHaveClass("tone-error");
    expect(within(table).getByText("Commented").closest(".my-status")).toHaveClass("tone-ok");
    expect(within(table).queryByLabelText("Your review of acme/shop#2")).toBeNull();
    expect(screen.getByRole("button", { name: "My review" })).toBeInTheDocument();
  });

  it("adds the links it finds, with the rest as the focus note, and shows what failed", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([]);
    const add = vi.spyOn(api, "addPrs").mockResolvedValue({
      added: [{ pr_id: 1, run_id: 1 }],
      errors: [{ url: "acme/gone#9", error: "not found" }],
      feature_id: null,
    });
    render(<Dashboard version={0} />);
    // Enter submits the bar, so several lines arrive by pasting.
    await screen.findByText("Nothing to review yet");
    await user.click(screen.getByLabelText("Pull request URLs"));
    await user.paste("https://github.com/o/r/pull/1\nacme/gone#9\nFocus on the totals.");
    expect(screen.getByLabelText("What will be analysed")).toHaveTextContent("2 pull requests");
    expect(screen.getByLabelText("What will be analysed")).toHaveTextContent("Focus: Focus on the totals.");
    await user.click(screen.getByRole("button", { name: "Analyse" }));
    expect(add).toHaveBeenCalledWith(["https://github.com/o/r/pull/1", "acme/gone#9"], {
      note: "Focus on the totals.",
      feature: false,
      featureName: "",
      kind: "feature",
    });
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("acme/gone#9: not found")).toBeInTheDocument();
  });

  it("says so when there is no link in the text", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([]);
    const add = vi.spyOn(api, "addPrs");
    render(<Dashboard version={0} />);
    await screen.findByText("Nothing to review yet");
    await user.click(screen.getByLabelText("Pull request URLs"));
    await user.paste("just words");
    await user.click(screen.getByRole("button", { name: "Analyse" }));
    expect(add).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent("No pull request link found.");
  });

  it("reviews several PRs as one feature and opens it", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([]);
    const add = vi.spyOn(api, "addPrs").mockResolvedValue({ added: [], errors: [], feature_id: 4 });
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<Dashboard version={0} />);
    await screen.findByText("Nothing to review yet");
    await user.click(screen.getByLabelText("Pull request URLs"));
    await user.paste("acme/api#1 acme/web#2 Check the refund flow.");
    await user.selectOptions(screen.getByLabelText("How to review them"), "feature");
    await user.type(screen.getByLabelText("Feature name"), "Refunds");
    await user.click(screen.getByRole("button", { name: "Analyse feature" }));
    expect(add).toHaveBeenCalledWith(["acme/api#1", "acme/web#2"], {
      note: "Check the refund flow.",
      feature: true,
      featureName: "Refunds",
      kind: "feature",
    });
    await waitFor(() => {
      expect(go).toHaveBeenCalledWith("/features/4");
    });
  });

  it("reviews the same change in several repositories as one batch", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([]);
    const add = vi.spyOn(api, "addPrs").mockResolvedValue({ added: [], errors: [], feature_id: 5 });
    vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<Dashboard version={0} />);
    await screen.findByText("Nothing to review yet");
    await user.click(screen.getByLabelText("Pull request URLs"));
    await user.paste("acme/api#1 acme/web#2 acme/jobs#3 Upgrade pydantic to v2.");
    await user.selectOptions(screen.getByLabelText("How to review them"), "batch");
    await user.type(screen.getByLabelText("Batch name"), "Pydantic 2");
    await user.click(screen.getByRole("button", { name: "Analyse batch" }));
    expect(add).toHaveBeenCalledWith(["acme/api#1", "acme/web#2", "acme/jobs#3"], {
      note: "Upgrade pydantic to v2.",
      feature: true,
      featureName: "Pydantic 2",
      kind: "batch",
    });
  });

  it("analyses each PR on its own unless asked otherwise", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([]);
    const add = vi.spyOn(api, "addPrs").mockResolvedValue({ added: [], errors: [], feature_id: null });
    render(<Dashboard version={0} />);
    await screen.findByText("Nothing to review yet");
    await user.click(screen.getByLabelText("Pull request URLs"));
    await user.paste("acme/api#1 acme/web#2");
    await user.selectOptions(screen.getByLabelText("How to review them"), "batch");
    await user.selectOptions(screen.getByLabelText("How to review them"), "separate");
    expect(screen.queryByLabelText("Batch name")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Analyse" }));
    expect(add).toHaveBeenCalledWith(["acme/api#1", "acme/web#2"], {
      note: "",
      feature: false,
      featureName: "",
      kind: "feature",
    });
  });

  it("lists a feature's PRs under one row that opens and closes", async () => {
    const user = userEvent.setup();
    const feature = {
      id: 4,
      label: "Refunds",
      kind: "feature" as const,
      member_count: 2,
      note: "",
    };
    vi.spyOn(api, "listPrs").mockResolvedValue([
      row({
        id: 1,
        number: 1,
        title: "API side",
        feature,
        verdict: "safe",
        risk_score: 20,
      }),
      row({
        id: 2,
        number: 2,
        title: "Web side",
        feature,
        verdict: "needs_changes",
        risk_score: 60,
      }),
      row({ id: 3, number: 3, title: "Alone", risk_score: 10 }),
    ]);
    render(<Dashboard version={0} />);
    const table = await screen.findByRole("table", { name: "Pull requests" });
    expect(within(table).getByRole("link", { name: "Refunds" })).toHaveAttribute("href", "/features/4");
    // Open at first: the feature's PRs follow its row.
    expect(within(table).getByText("API side")).toBeInTheDocument();
    expect(within(table).getByText("Web side")).toBeInTheDocument();
    expect(within(table).getByText("Alone")).toBeInTheDocument();
    expect(within(table).getByText("2 of 2 analysed · 1 needs changes")).toBeInTheDocument();
    await user.click(
      within(table).getByRole("button", {
        name: "Hide the pull requests of Refunds",
      }),
    );
    expect(within(table).queryByText("API side")).toBeNull();
    // Closed, the row names its PRs, riskiest first as the list is sorted.
    expect(within(table).getByText("acme/shop#2 · acme/shop#1")).toBeInTheDocument();
    await user.click(
      within(table).getByRole("button", {
        name: "List the pull requests of Refunds",
      }),
    );
    expect(within(table).getByText("API side")).toBeInTheDocument();
  });
});
