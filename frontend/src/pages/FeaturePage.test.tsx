import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, featuresApi, relatedApi } from "../api";
import * as hooks from "../lib/hooks";
import { makeDetail, makeFinding } from "../test-fixtures";
import type { Draft, FeatureDetail, FeatureMember } from "../types";
import { FeaturePage } from "./FeaturePage";

function draft(overrides: Partial<Draft>): Draft {
  return {
    id: 1,
    source_finding_id: null,
    origin: "finding",
    path: "api.py",
    side: "RIGHT",
    start_line: 5,
    end_line: 5,
    generated_body: "Validate the sort.",
    body: "Validate the sort.",
    edited: false,
    suggestion_code: null,
    severity: "high",
    category: "security",
    state: "draft",
    outdated_reason: null,
    ...overrides,
  };
}

function member(id: number, repo: string, overrides: Partial<FeatureMember> = {}): FeatureMember {
  return {
    ...makeDetail().pr,
    id,
    repo,
    number: id,
    title: `PR ${String(id)}`,
    summary: `Summary of **${repo}**.`,
    verdict_reason: null,
    needs_cross_check: false,
    review_body: "",
    drafts: [],
    ...overrides,
  };
}

function feature(overrides: Partial<FeatureDetail> = {}): FeatureDetail {
  return {
    id: 4,
    name: "Refunds",
    label: "Refunds",
    note: "Refunds stay idempotent.",
    kind: "feature",
    relation: "cross-service",
    formed_by: "manual",
    created_at: "2026-11-23T10:00:00",
    verdict: "needs_changes",
    risk_score: 60,
    counts: { members: 2, analysed: 2, running: 0, needs_changes: 1 },
    members: [
      member(1, "acme/api", {
        drafts: [draft({ id: 11 }), draft({ id: 12, state: "selected", path: null })],
      }),
      member(2, "acme/web", { needs_cross_check: true }),
    ],
    cross_findings: [
      {
        ...makeFinding(),
        id: 99,
        title: "Field renamed on one side only",
        severity: "high",
        why_it_matters: "The web reads `total`.",
        related: {
          repo: "acme/web",
          pr_id: 2,
          number: 2,
          path: "web/total.ts",
          start_line: 3,
          end_line: 3,
          quote: "total",
          anchored: true,
          in_diff: true,
          fix_in: "other",
        },
        pr_id: 1,
        pr_label: "acme/api#1",
      },
    ],
    overview: {
      kind: "feature",
      changes: [],
      outliers: [],
      summary: "The API adds refunds; the web shows them.",
      order: [{ pr: "acme/api#1", reason: "The endpoint comes first." }],
      flow: [{ from_repo: "acme/web", to_repo: "acme/api", what: "POST /refunds" }],
      risks: [{ text: "The web retries without a key.", prs: ["acme/web#2"] }],
      error: null,
      written_at: "2026-11-23T10:00:00",
      stale: false,
      writing: false,
    },
    ...overrides,
  };
}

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
