import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, featuresApi, relatedApi } from "../api";
import * as hooks from "../lib/hooks";
import { makeFeature as feature, makeFinding } from "../test-fixtures";
import { FeaturePage } from "./FeaturePage";

describe("FeaturePage", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("shows the overview, the PRs, the findings between them and the drafts", async () => {
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    render(<FeaturePage featureId={4} version={0} />);
    expect(await screen.findByRole("heading", { name: "Refunds" })).toBeInTheDocument();
    expect(screen.getByText("The API adds refunds; the web shows them.")).toBeInTheDocument();
    expect(screen.getByText("— The endpoint comes first.")).toBeInTheDocument();
    expect(screen.getByText(": POST /refunds")).toBeInTheDocument();
    expect(screen.getByText("The web retries without a key.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "PR 1" })).toHaveAttribute("href", "/prs/1");
    expect(screen.getByText("cross-check due")).toBeInTheDocument();
    const between = screen.getByRole("region", { name: "Between the PRs (1)" });
    expect(within(between).getByText(/acme\/api#1 .* ↔ acme\/web#2 web\/total\.ts:3/)).toBeInTheDocument();
    const drafts = screen.getByRole("region", { name: "Review comments (2)" });
    expect(within(drafts).getByText("1 of 2 to post included")).toBeInTheDocument();
    expect(within(drafts).getAllByRole("link", { name: "Preview and post" })[0]).toHaveAttribute(
      "href",
      "/prs/1?tab=review",
    );
  });

  it("shows the switcher and every PR's findings, the minor ones folded away", async () => {
    vi.spyOn(featuresApi, "get").mockResolvedValue(
      feature({
        findings: [
          { ...makeFinding(), id: 7, severity: "high", title: "Refund not idempotent", path: "api.py", start_line: 9, pr_id: 1, pr_label: "acme/api#1" },
          { ...makeFinding(), id: 8, severity: "nit", title: "Spelling", path: null, start_line: null, pr_id: 2, pr_label: "acme/web#2" },
        ],
      }),
    );
    render(<FeaturePage featureId={4} version={0} />);
    const switcher = await screen.findByRole("navigation", { name: "Pull requests in this feature" });
    expect(within(switcher).getByRole("link", { name: /Refunds/ })).toHaveAttribute("aria-current", "page");
    expect(within(switcher).getByRole("link", { name: /web#2/ })).toHaveAttribute("href", "/prs/2");
    const findings = screen.getByRole("region", { name: "Findings in the PRs (2)" });
    expect(within(findings).getByRole("link", { name: "Refund not idempotent" })).toHaveAttribute("href", "/prs/1?finding=7");
    expect(within(findings).getByText("acme/api#1 api.py:9")).toBeInTheDocument();
    expect(within(findings).getByText("1 low or nit finding")).toBeInTheDocument();
    // A feature without diagrams to join has no diagram section.
    expect(screen.queryByRole("region", { name: "The flow across the PRs" })).toBeNull();
    // The findings between the PRs open the finding itself.
    const between = screen.getByRole("region", { name: "Between the PRs (1)" });
    expect(within(between).getByRole("link", { name: "Field renamed on one side only" })).toHaveAttribute("href", "/prs/1?finding=99");
  });

  it("dismisses a finding from the list, with Undo", async () => {
    const user = userEvent.setup();
    const found = { ...makeFinding(), id: 7, severity: "high" as const, title: "Refund not idempotent", pr_id: 1, pr_label: "acme/api#1" };
    const get = vi.spyOn(featuresApi, "get").mockResolvedValue(feature({ findings: [found] }));
    const setState = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    render(<FeaturePage featureId={4} version={0} />);
    await user.click(await screen.findByRole("button", { name: "Dismiss: Refund not idempotent" }));
    expect(setState).toHaveBeenCalledWith(7, "dismissed");
    const recent = await screen.findByRole("list", { name: "Dismissed just now" });
    expect(recent).toHaveTextContent("Dismissed: Refund not idempotent (acme/api#1)");
    get.mockResolvedValue(feature({ findings: [] }));
    await user.click(within(recent).getByRole("button", { name: "Undo dismissing: Refund not idempotent" }));
    expect(setState).toHaveBeenLastCalledWith(7, "open");
    await waitFor(() => {
      expect(screen.queryByRole("list", { name: "Dismissed just now" })).toBeNull();
    });
  });

  it("shows why a dismissal failed", async () => {
    const user = userEvent.setup();
    const found = { ...makeFinding(), id: 7, title: "Refund not idempotent", pr_id: 1, pr_label: "acme/api#1" };
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature({ findings: [found] }));
    vi.spyOn(api, "setFindingState").mockRejectedValue(new Error("gone"));
    render(<FeaturePage featureId={4} version={0} />);
    await user.click(await screen.findByRole("button", { name: "Dismiss: Refund not idempotent" }));
    expect(await screen.findByText("gone")).toBeInTheDocument();
  });

  it("says when no PR has findings", async () => {
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    render(<FeaturePage featureId={4} version={0} />);
    expect(await screen.findByText("No open findings in any PR.")).toBeInTheDocument();
  });

  it("says when the overview is not written yet, failed or is out of date", async () => {
    const overview = {
      ...feature().overview,
      summary: "",
      order: [],
      flow: [],
      risks: [],
    };
    vi.spyOn(featuresApi, "get").mockResolvedValue(
      feature({
        overview: { ...overview, stale: true, error: "model unavailable" },
      }),
    );
    render(<FeaturePage featureId={4} version={0} />);
    expect(await screen.findByText(/Written before the latest analyses/)).toBeInTheDocument();
    expect(screen.getByText("The overview could not be written: model unavailable")).toBeInTheDocument();
  });

  it("shows a batch: what each PR changes and the PRs that differ", async () => {
    const overview = {
      ...feature().overview,
      kind: "batch" as const,
      summary: "All three move to pydantic 2.",
      order: [],
      flow: [],
      changes: [{ pr: "acme/api#1", what: "pydantic 1.10 to 2.5" }],
      outliers: [{ text: "The web leaves its lockfile alone.", prs: ["acme/web#2"] }],
      risks: [],
    };
    vi.spyOn(featuresApi, "get").mockResolvedValue(
      feature({
        kind: "batch",
        relation: "batch",
        overview,
        cross_findings: [],
      }),
    );
    render(<FeaturePage featureId={4} version={0} />);
    expect(await screen.findByRole("heading", { name: "The batch as a whole" })).toBeInTheDocument();
    expect(screen.getByText(/^The same change in each repository ·/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "What each PR changes" })).toBeInTheDocument();
    expect(screen.getByText("— pydantic 1.10 to 2.5")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "PRs that differ from the rest" })).toBeInTheDocument();
    expect(screen.getByText("The web leaves its lockfile alone.")).toBeInTheDocument();
    expect(screen.getByText("No PR differs from the others.")).toBeInTheDocument();
    expect(screen.getByLabelText("Review as")).toHaveValue("batch");
  });

  it("switches between a feature and a batch", async () => {
    const user = userEvent.setup();
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    const save = vi.spyOn(featuresApi, "save").mockResolvedValue({ id: 4, name: "Refunds", note: "", kind: "batch" });
    render(<FeaturePage featureId={4} version={0} />);
    expect(await screen.findByText(/where they call or depend on each other/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Review as"), "batch");
    expect(save).toHaveBeenCalledWith(4, { kind: "batch" });
  });

  it("saves the name and the focus note", async () => {
    const user = userEvent.setup();
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    const save = vi.spyOn(featuresApi, "save").mockResolvedValue({
      id: 4,
      name: "Refunds",
      note: "x",
      kind: "feature",
    });
    render(<FeaturePage featureId={4} version={0} />);
    const note = await screen.findByLabelText("Focus note");
    await user.clear(note);
    await user.type(note, "Check retries.");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(save).toHaveBeenCalledWith(4, {
      name: "Refunds",
      note: "Check retries.",
    });
  });

  it("runs the feature's actions", async () => {
    const user = userEvent.setup();
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    const analyse = vi.spyOn(featuresApi, "analyse").mockResolvedValue({ run_ids: [1, 2] });
    const overview = vi.spyOn(featuresApi, "writeOverview").mockResolvedValue({ queued: true });
    const generate = vi.spyOn(featuresApi, "generateDrafts").mockResolvedValue({ pr_ids: [1, 2] });
    const add = vi.spyOn(featuresApi, "addMembers").mockResolvedValue({ added: [3], errors: [] });
    const leave = vi.spyOn(relatedApi, "leave").mockResolvedValue({});
    render(<FeaturePage featureId={4} version={0} />);
    await user.click(await screen.findByRole("button", { name: "Analyse again" }));
    expect(analyse).toHaveBeenCalledWith(4, false);
    await user.click(screen.getByRole("button", { name: "Write again" }));
    expect(overview).toHaveBeenCalledWith(4);
    await user.click(screen.getByRole("button", { name: "Draft comments for every PR" }));
    expect(generate).toHaveBeenCalledWith(4);
    expect(await screen.findByText(/Drafting…/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Add pull requests to the feature"), "acme/docs#3");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(add).toHaveBeenCalledWith(4, ["acme/docs#3"]);
    const web = screen.getByRole("link", { name: "PR 2" }).closest("li");
    if (!web) throw new Error("a PR is a list item");
    await user.click(within(web).getByRole("button", { name: "Take out" }));
    expect(leave).toHaveBeenCalledWith(2);
  });

  it("edits, includes and discards drafts", async () => {
    const user = userEvent.setup();
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    const patch = vi.spyOn(api, "patchDraft").mockResolvedValue({});
    render(<FeaturePage featureId={4} version={0} />);
    const box = await screen.findByLabelText("Comment on api.py:5");
    await user.type(box, " Now.");
    const item = box.closest("li");
    if (!item) throw new Error("a draft is a list item");
    await user.click(within(item).getByRole("button", { name: "Save" }));
    expect(patch).toHaveBeenCalledWith(11, { body: "Validate the sort. Now." });
    await user.click(screen.getByRole("button", { name: "Include" }));
    expect(patch).toHaveBeenCalledWith(11, { state: "selected" });
    await user.click(screen.getByRole("button", { name: "Leave out" }));
    expect(patch).toHaveBeenCalledWith(12, { state: "draft" });
    await user.click(within(item).getByRole("button", { name: "Discard" }));
    expect(patch).toHaveBeenCalledWith(11, { state: "discarded" });
  });

  it("shows errors from the server", async () => {
    const user = userEvent.setup();
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    vi.spyOn(featuresApi, "analyse").mockRejectedValue(new Error("busy"));
    vi.spyOn(featuresApi, "addMembers").mockResolvedValue({
      added: [],
      errors: [{ url: "acme/x#1", error: "gone" }],
    });
    render(<FeaturePage featureId={4} version={0} />);
    await user.click(await screen.findByRole("button", { name: "Analyse again" }));
    expect(await screen.findByText("busy")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add" }));
    await user.type(screen.getByLabelText("Add pull requests to the feature"), "words");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(screen.getByText("No pull request link found.")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("Add pull requests to the feature"));
    await user.type(screen.getByLabelText("Add pull requests to the feature"), "acme/x#1");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("acme/x#1: gone")).toBeInTheDocument();
  });

  it("goes back to the list", async () => {
    const user = userEvent.setup();
    vi.spyOn(featuresApi, "get").mockResolvedValue(feature());
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    render(<FeaturePage featureId={4} version={0} />);
    await user.click(await screen.findByRole("link", { name: "Pull requests" }));
    await waitFor(() => {
      expect(go).toHaveBeenCalledWith("/");
    });
  });

  it("shows a load error", async () => {
    vi.spyOn(featuresApi, "get").mockRejectedValue(new Error("feature not found"));
    render(<FeaturePage featureId={4} version={0} />);
    expect(await screen.findByText("feature not found")).toBeInTheDocument();
  });
});
