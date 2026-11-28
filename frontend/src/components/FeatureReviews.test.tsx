import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError, featuresApi } from "../api";
import { makeFeature, makeFeatureMember } from "../test-fixtures";
import type { FeatureReviewPreview, ReviewEvent } from "../types";
import { FeatureReviews } from "./FeatureReviews";

function preview(prId: number, label: string, event: ReviewEvent, overrides: Partial<FeatureReviewPreview> = {}): FeatureReviewPreview {
  return {
    pr_id: prId,
    label,
    problems: [],
    plan: {
      creates_review: true,
      replies: [],
      payload: {
        commit_id: "abcdef1234567890",
        event,
        body: event === "APPROVE" ? "" : "Reads the new field.",
        comments: [{ path: "api.py", body: "Validate the sort.", line: 5, side: "RIGHT" }],
      },
      fingerprint: `${"0".repeat(63)}${String(prId)}`,
      problems: [],
      moved_to_body: [],
      duplicates: [],
    },
    ...overrides,
  };
}

describe("FeatureReviews", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("previews every PR's review together, then posts them", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    const saveBody = vi.spyOn(api, "setReviewBody").mockResolvedValue({});
    const previewAll = vi.spyOn(featuresApi, "previewReviews").mockResolvedValue({
      reviews: [preview(1, "acme/api#1", "APPROVE"), preview(2, "acme/web#2", "COMMENT")],
    });
    const postAll = vi.spyOn(featuresApi, "postReviews").mockResolvedValue({
      results: [
        { pr_id: 1, label: "acme/api#1", html_url: "https://github.com/acme/api/pull/1#r1", error: null },
        { pr_id: 2, label: "acme/web#2", html_url: "", error: "The PR has new commits." },
      ],
    });
    render(<FeatureReviews feature={makeFeature()} onChanged={changed} />);
    expect(screen.getByText("acme/api#1: Comment · acme/web#2: Comment")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Verdict on GitHub for acme/api#1"), "APPROVE");
    const summary = screen.getByLabelText("Review summary for acme/web#2");
    await user.clear(summary);
    await user.type(summary, "Reads the new field.");
    await user.tab();
    expect(saveBody).toHaveBeenCalledWith(2, "Reads the new field.");
    await user.click(screen.getByRole("button", { name: "Preview all 2 reviews" }));
    expect(previewAll).toHaveBeenCalledWith(4, [
      { pr_id: 1, event: "APPROVE", body: "" },
      { pr_id: 2, event: "COMMENT", body: "Reads the new field." },
    ]);

    const sheet = await screen.findByTestId("post-all-preview");
    expect(within(sheet).getByRole("heading", { name: "These are exactly the reviews that will be sent" })).toBeInTheDocument();
    const api1 = within(sheet).getByRole("listitem", { name: "Review of acme/api#1" });
    expect(api1).toHaveTextContent("Approve");
    expect(api1).toHaveTextContent("1 inline comment");
    await user.click(within(sheet).getByRole("button", { name: "Post 2 reviews" }));
    expect(postAll).toHaveBeenCalledWith(4, [
      { pr_id: 1, event: "APPROVE", body: "", expected_plan: `${"0".repeat(63)}1`, allow_duplicates: false },
      { pr_id: 2, event: "COMMENT", body: "Reads the new field.", expected_plan: `${"0".repeat(63)}2`, allow_duplicates: false },
    ]);
    const posted = await screen.findByRole("status", { name: "Posted reviews" });
    expect(within(posted).getByRole("link", { name: "Open on GitHub" })).toHaveAttribute(
      "href",
      "https://github.com/acme/api/pull/1#r1",
    );
    expect(posted).toHaveTextContent("acme/web#2 not posted: The PR has new commits.");
    expect(changed).toHaveBeenCalled();
  });

  it("holds the post back while a review has a problem or a possible duplicate", async () => {
    const user = userEvent.setup();
    const feature = makeFeature({
      members: [makeFeatureMember(1, "acme/api", { verdict: "needs_changes" }), makeFeatureMember(2, "acme/web")],
    });
    vi.spyOn(featuresApi, "previewReviews").mockResolvedValue({
      reviews: [
        preview(1, "acme/api#1", "APPROVE", {
          plan: {
            ...(preview(1, "acme/api#1", "APPROVE").plan ?? ({} as never)),
            duplicates: [{ draft_id: 11, thread_author: "bob", thread_url: "", similarity: 0.9 }],
          },
        }),
        preview(2, "acme/web#2", "COMMENT", { plan: null, problems: ["the PR has not been analysed yet"] }),
      ],
    });
    render(<FeatureReviews feature={feature} onChanged={vi.fn()} />);
    await user.selectOptions(screen.getByLabelText("Verdict on GitHub for acme/api#1"), "APPROVE");
    await user.click(screen.getByRole("button", { name: "Preview all 2 reviews" }));
    const sheet = await screen.findByTestId("post-all-preview");
    expect(within(sheet).getByText(/Assay's verdict for this PR is Needs changes/)).toBeInTheDocument();
    expect(within(sheet).getByRole("alert")).toHaveTextContent("the PR has not been analysed yet");
    const postButton = within(sheet).getByRole("button", { name: "Post 2 reviews" });
    expect(postButton).toBeDisabled();
    await user.click(within(sheet).getByRole("checkbox", { name: /looks like a comment already on the PR/ }));
    expect(postButton).toBeDisabled();
    await user.click(within(sheet).getByRole("button", { name: "Back to the comments" }));
    expect(screen.getByRole("button", { name: "Preview all 2 reviews" })).toBeInTheDocument();
  });

  it("leaves out PRs you untick and PRs not analysed, and shows refusals", async () => {
    const user = userEvent.setup();
    const feature = makeFeature({
      members: [makeFeatureMember(1, "acme/api"), makeFeatureMember(2, "acme/web", { summary: null })],
    });
    const previewAll = vi
      .spyOn(featuresApi, "previewReviews")
      .mockRejectedValue(new ApiError(409, "refused", ["acme/api#1: Nothing to post."]));
    render(<FeatureReviews feature={feature} onChanged={vi.fn()} />);
    expect(screen.getByRole("checkbox", { name: "Post a review on acme/web#2" })).toBeDisabled();
    expect(screen.getByText("Not analysed yet, so it cannot be posted from here.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Preview the review" }));
    expect(previewAll).toHaveBeenCalledWith(4, [{ pr_id: 1, event: "COMMENT", body: "" }]);
    expect(await screen.findByText("acme/api#1: Nothing to post.")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Post a review on acme/api#1" }));
    expect(screen.getByText("Choose at least one PR to post a review on.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preview the review" })).toBeDisabled();
  });
});
