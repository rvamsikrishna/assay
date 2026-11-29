import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApiError, api } from "../api";
import { makeDetail, makeDraft, makeThread } from "../test-fixtures";
import type { ReviewPlanResponse } from "../types";
import { ReviewPanel } from "./ReviewPanel";

const plan: ReviewPlanResponse = {
  creates_review: true,
  replies: [],
  payload: {
    commit_id: "a".repeat(40),
    event: "COMMENT",
    body: "Two problems.",
    comments: [{ path: "api.py", body: "Use an allow-list.", line: 6, side: "RIGHT" }],
  },
  problems: [],
  moved_to_body: [],
  duplicates: [],
  fingerprint: "f".repeat(64),
};

function posted(url: string, replyErrors: string[] = []) {
  return { id: 1, html_url: url, github_review_id: 1, replies_posted: 0, reply_errors: replyErrors };
}

describe("ReviewPanel", () => {
  it("lists outdated drafts apart, with why, and only lets you discard them", async () => {
    const user = userEvent.setup();
    const patch = vi.spyOn(api, "patchDraft").mockResolvedValue(makeDraft({ state: "discarded" }));
    const onChanged = vi.fn();
    const detail = makeDetail({
      drafts: [
        makeDraft({ id: 1, body: "Still good." }),
        makeDraft({ id: 2, body: "Was about old code.", state: "outdated", outdated_reason: "the lines it was on changed in the new commits" }),
      ],
    });
    render(<ReviewPanel detail={detail} onChanged={onChanged} />);
    expect(screen.getAllByLabelText("Include in review")).toHaveLength(1);
    const outdated = screen.getByTestId("outdated-drafts");
    expect(within(outdated).getByText("Outdated drafts (1)")).toBeInTheDocument();
    await user.click(within(outdated).getByText("Outdated drafts (1)"));
    expect(within(outdated).getByText("the lines it was on changed in the new commits")).toBeInTheDocument();
    await user.click(within(outdated).getByRole("button", { name: "Discard" }));
    expect(patch).toHaveBeenCalledWith(2, { state: "discarded" });
    expect(onChanged).toHaveBeenCalled();
  });

  it("shows posted reviews and how many of their comments are outdated", () => {
    const detail = makeDetail({
      posted_reviews: [
        { id: 7, event: "REQUEST_CHANGES", html_url: "https://github.com/x", head_sha: "c".repeat(40), posted_at: null, comment_count: 3, outdated_count: 1 },
      ],
    });
    render(<ReviewPanel detail={detail} onChanged={vi.fn()} />);
    expect(screen.getByTestId("posted-review-7")).toHaveTextContent(
      "request changes on ccccccc, 3 comment(s) (1 outdated by later commits)",
    );
  });

  it("shows what happened to each posted comment", async () => {
    const user = userEvent.setup();
    const comment = {
      id: 1,
      path: "api.py",
      side: "RIGHT" as const,
      line: 6,
      start_line: null,
      html_url: "https://github.com/x#c1",
      body: "Use an allow-list.",
      outdated: true,
      resolved: true,
      lines_changed: true,
      replies: 2,
    };
    const detail = makeDetail({
      posted_reviews: [
        {
          id: 7,
          event: "COMMENT",
          html_url: "https://github.com/x",
          head_sha: "c".repeat(40),
          posted_at: null,
          comment_count: 2,
          outdated_count: 1,
          comments: [comment, { ...comment, id: 2, line: 11, resolved: false, lines_changed: false, replies: 0, body: "x".repeat(150) }],
        },
      ],
    });
    render(<ReviewPanel detail={detail} onChanged={vi.fn()} />);
    const summary = screen.getByText("1 resolved, 1 with the code changed since, 2 replies");
    await user.click(summary);
    const first = screen.getByTestId("posted-comment-1");
    expect(within(first).getByRole("link", { name: "api.py:6" })).toHaveAttribute("href", "https://github.com/x#c1");
    expect(first).toHaveTextContent("resolved");
    expect(first).toHaveTextContent("code changed");
    expect(first).toHaveTextContent("2 replies");
    const second = screen.getByTestId("posted-comment-2");
    expect(second).not.toHaveTextContent("resolved");
    expect(second).toHaveTextContent(`${"x".repeat(120)}…`);
  });

  it("waits for a ticked draft to come back from the server before previewing", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "patchDraft").mockResolvedValue(makeDraft({ state: "selected" }));
    const preview = vi.spyOn(api, "previewReview").mockResolvedValue(plan);
    const { rerender } = render(
      <ReviewPanel detail={makeDetail({ drafts: [makeDraft({ state: "draft" })] })} onChanged={vi.fn()} />,
    );
    await user.click(screen.getByLabelText("Include in review"));
    expect(screen.getByLabelText("Include in review")).toBeChecked();
    const previewButton = screen.getByRole("button", { name: "Preview what will be sent" });
    // Saved, but the reload with the new state has not arrived: a preview now would vanish.
    expect(previewButton).toBeDisabled();

    rerender(<ReviewPanel detail={makeDetail({ drafts: [makeDraft({ state: "selected" })] })} onChanged={vi.fn()} />);
    expect(previewButton).toBeEnabled();
    await user.click(previewButton);
    expect(preview).toHaveBeenCalledOnce();
    expect(await screen.findByTestId("preview")).toHaveTextContent("1 inline comment");
  });

  it("cannot post before a preview, and posts exactly what was previewed", async () => {
    const user = userEvent.setup();
    const previewSpy = vi.spyOn(api, "previewReview").mockResolvedValue(plan);
    const postSpy = vi.spyOn(api, "postReview").mockResolvedValue(posted("https://github.com/x"));
    const onChanged = vi.fn();
    render(<ReviewPanel detail={makeDetail({ drafts: [makeDraft({ state: "selected" })] })} onChanged={onChanged} />);

    expect(screen.getByRole("button", { name: "Post review to GitHub" })).toBeDisabled();

    await user.click(screen.getByLabelText("Request changes"));
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    expect(previewSpy).toHaveBeenCalledWith(1, "REQUEST_CHANGES", "Two problems.");
    const sheet = await screen.findByTestId("preview");
    expect(sheet).toHaveTextContent("1 inline comment");
    // The working post button exists only on the preview sheet.
    const postButton = within(sheet).getByRole("button", { name: "Post review" });
    expect(postButton).toBeEnabled();

    await user.click(postButton);
    expect(postSpy).toHaveBeenCalledWith(1, "REQUEST_CHANGES", "Two problems.", "f".repeat(64), false);
    expect(await screen.findByRole("status")).toHaveTextContent("Posted.");
    expect(onChanged).toHaveBeenCalled();
  });

  it("changing the verdict after a preview requires a new preview", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "previewReview").mockResolvedValue(plan);
    render(<ReviewPanel detail={makeDetail({ drafts: [makeDraft({ state: "selected" })] })} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    await screen.findByTestId("preview");
    await user.click(screen.getByRole("button", { name: "Edit drafts" }));
    await user.click(screen.getByLabelText("Approve"));
    expect(screen.queryByTestId("preview")).toBeNull();
    expect(screen.getByRole("button", { name: "Post review to GitHub" })).toBeDisabled();
  });

  it("blocks posting while there are problems", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "previewReview").mockResolvedValue({ ...plan, problems: ["The PR has new commits."] });
    render(<ReviewPanel detail={makeDetail()} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    expect(await screen.findByText("The PR has new commits.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Post review" })).toBeDisabled();
  });

  it("requires confirmation to post likely duplicates", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "previewReview").mockResolvedValue({
      ...plan,
      duplicates: [{ draft_id: 10, thread_author: "bob", thread_url: "", similarity: 0.8 }],
    });
    const postSpy = vi.spyOn(api, "postReview").mockResolvedValue(posted(""));
    render(<ReviewPanel detail={makeDetail()} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    expect(await screen.findByText(/resembles a comment by bob/)).toBeInTheDocument();
    const postButton = screen.getByRole("button", { name: "Post review" });
    expect(postButton).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Keep both" }));
    await user.click(postButton);
    expect(postSpy).toHaveBeenCalledWith(1, "COMMENT", "Two problems.", "f".repeat(64), true);
  });

  it("shows server-side problems from a refused post", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "previewReview").mockResolvedValue(plan);
    vi.spyOn(api, "postReview").mockRejectedValue(new ApiError(409, "x", ["You have a pending review."]));
    render(<ReviewPanel detail={makeDetail()} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    await user.click(await screen.findByRole("button", { name: "Post review" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You have a pending review.");
  });

  it("saves an edited summary before previewing", async () => {
    const user = userEvent.setup();
    const saveSpy = vi.spyOn(api, "setReviewBody").mockResolvedValue({});
    const previewSpy = vi.spyOn(api, "previewReview").mockResolvedValue(plan);
    render(<ReviewPanel detail={makeDetail()} onChanged={vi.fn()} />);
    const summary = screen.getByLabelText("Review summary");
    await user.clear(summary);
    await user.type(summary, "Looks fine.");
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledWith(1, "COMMENT", "Looks fine.");
    });
    expect(saveSpy).toHaveBeenCalledWith(1, "Looks fine.");
  });

  it("selects, edits and discards drafts", async () => {
    const user = userEvent.setup();
    const patchSpy = vi.spyOn(api, "patchDraft").mockResolvedValue({});
    const onChanged = vi.fn();
    render(
      <ReviewPanel
        detail={makeDetail({ drafts: [makeDraft({ suggestion_code: "    safe()" })] })}
        onChanged={onChanged}
      />,
    );
    await user.click(screen.getByLabelText("Include in review"));
    expect(patchSpy).toHaveBeenLastCalledWith(10, { state: "selected" });

    await user.click(screen.getByRole("button", { name: "Edit" }));
    const text = screen.getByLabelText("Comment text");
    await user.clear(text);
    await user.type(text, "Better words.");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(patchSpy).toHaveBeenLastCalledWith(10, { body: "Better words." });

    await user.click(screen.getByRole("button", { name: "Remove suggestion" }));
    expect(patchSpy).toHaveBeenLastCalledWith(10, { clear_suggestion: true });

    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(patchSpy).toHaveBeenLastCalledWith(10, { state: "discarded" });
    expect(onChanged).toHaveBeenCalledTimes(4);
  });

  it("saves a draft with Ctrl+Enter, cancels with Escape, and stays open when saving fails", async () => {
    const user = userEvent.setup();
    const patchSpy = vi.spyOn(api, "patchDraft").mockRejectedValueOnce(new Error("offline")).mockResolvedValue({});
    render(<ReviewPanel detail={makeDetail({ drafts: [makeDraft()] })} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Edit" }));
    const text = screen.getByLabelText("Comment text");
    await user.clear(text);
    await user.type(text, "Sharper.");
    await user.keyboard("{Control>}{Enter}{/Control}");
    expect(patchSpy).toHaveBeenLastCalledWith(10, { body: "Sharper." });
    // The save failed: the text and the error are still there.
    expect(await screen.findByText("offline")).toBeInTheDocument();
    expect(screen.getByLabelText("Comment text")).toHaveValue("Sharper.");
    await user.keyboard("{Control>}{Enter}{/Control}");
    await waitFor(() => {
      expect(screen.queryByLabelText("Comment text")).not.toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: "Edit" }));
    await user.type(screen.getByLabelText("Comment text"), " more");
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText("Comment text")).not.toBeInTheDocument();
    expect(patchSpy).toHaveBeenCalledTimes(2);
  });

  it("starts on Request changes when Assay's verdict is Needs changes, and says why", () => {
    const base = makeDetail();
    const run = base.done_run;
    if (run === null) throw new Error("fixture has no run");
    render(<ReviewPanel detail={makeDetail({ done_run: { ...run, verdict: "needs_changes" } })} onChanged={vi.fn()} />);
    expect(screen.getByLabelText("Request changes")).toBeChecked();
    expect(screen.getByTestId("suggested-event")).toHaveTextContent(
      "Assay's verdict, Needs changes, suggests Request changes.",
    );
  });

  it("never starts on Approve, even when the verdict is safe", () => {
    const base = makeDetail();
    const run = base.done_run;
    if (run === null) throw new Error("fixture has no run");
    render(<ReviewPanel detail={makeDetail({ done_run: { ...run, verdict: "safe" } })} onChanged={vi.fn()} />);
    expect(screen.getByLabelText("Comment")).toBeChecked();
    expect(screen.getByTestId("suggested-event")).toHaveTextContent("suggests Approve.");
  });

  it("generates a review and says when a draft goes in the body", async () => {
    const user = userEvent.setup();
    const generateSpy = vi.spyOn(api, "generateReview").mockResolvedValue({});
    render(
      <ReviewPanel detail={makeDetail({ drafts: [makeDraft({ start_line: null, end_line: null })] })} onChanged={vi.fn()} />,
    );
    expect(screen.getByText("api.py (goes in the review body)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Regenerate unedited drafts" }));
    expect(generateSpy).toHaveBeenCalledWith(1);
  });

  it("disables generation while a review is being written", () => {
    const detail = makeDetail();
    detail.pr.job = "generate_review";
    render(<ReviewPanel detail={detail} onChanged={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Writing comments…" })).toBeDisabled();
  });

  it("writes only the shortlist, and says when it is written", async () => {
    const user = userEvent.setup();
    const generateSpy = vi.spyOn(api, "generateReview").mockResolvedValue({});
    const picked = makeDetail().findings.map((f, i) => ({ ...f, id: 40 + i, shortlisted: true }));
    const { rerender } = render(<ReviewPanel detail={makeDetail({ findings: picked, drafts: [] })} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: `Write the shortlist only (${String(picked.length)})` }));
    expect(generateSpy).toHaveBeenCalledWith(1, true);
    const written = picked.map((f, i) => makeDraft({ id: 70 + i, source_finding_id: f.id, state: "selected" }));
    rerender(<ReviewPanel detail={makeDetail({ findings: picked, drafts: written })} onChanged={vi.fn()} />);
    expect(screen.getByRole("button", { name: `Shortlist written (${String(picked.length)})` })).toBeDisabled();
  });

  it("offers no shortlist button without a shortlist", () => {
    render(<ReviewPanel detail={makeDetail()} onChanged={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /shortlist/i })).toBeNull();
  });
});

describe("ReviewPanel with the follow-up", () => {
  const waiting = makeThread({
    id: 7,
    my_replies: [{ id: 3, body: "Still unchecked.", state: "selected", html_url: "", posted_at: null }],
  });
  const followUp = {
    status: null,
    counts: null,
    readiness: { event: "APPROVE" as const, reasons: ["Every comment is fixed or settled."] },
    new_since_review: [],
    comments: [waiting],
    points: [],
  };

  it("sends your replies alone, without a review", async () => {
    const user = userEvent.setup();
    const replyPlan: ReviewPlanResponse = {
      ...plan,
      creates_review: false,
      replies: [{ reply_id: 3, path: "api.py", line: 6, body: "Still unchecked." }],
      payload: { ...plan.payload, body: "", comments: [] },
    };
    vi.spyOn(api, "previewReview").mockResolvedValue(replyPlan);
    const postSpy = vi.spyOn(api, "postReview").mockResolvedValue({ ...posted("https://github.com/r"), id: null });
    render(<ReviewPanel detail={makeDetail({ follow_up: followUp })} onChanged={vi.fn()} />);
    expect(screen.getByText(/1 reply/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    const sheet = await screen.findByTestId("preview");
    expect(sheet).toHaveTextContent("Only your replies in earlier threads: no review is created.");
    expect(within(sheet).getByTestId("preview-reply-3")).toHaveTextContent("Still unchecked.");
    await user.click(within(sheet).getByRole("button", { name: "Post replies" }));
    expect(postSpy).toHaveBeenCalled();
    expect(await screen.findByRole("status")).toHaveTextContent("Posted.");
  });

  it("says when a reply did not go out", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "previewReview").mockResolvedValue({
      ...plan,
      replies: [{ reply_id: 3, path: "api.py", line: 6, body: "Still unchecked." }],
    });
    vi.spyOn(api, "postReview").mockResolvedValue(posted("https://github.com/r", ["reply on api.py line 6: 404"]));
    render(<ReviewPanel detail={makeDetail({ follow_up: followUp })} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Preview what will be sent" }));
    const sheet = await screen.findByTestId("preview");
    expect(sheet).toHaveTextContent("then your reply in earlier threads");
    await user.click(within(sheet).getByRole("button", { name: "Post review" }));
    expect(await screen.findByText(/Not every reply went out: reply on api.py line 6: 404/)).toBeInTheDocument();
  });

  it("offers the follow-up's suggested review type", async () => {
    const user = userEvent.setup();
    render(<ReviewPanel detail={makeDetail({ follow_up: followUp })} onChanged={vi.fn()} />);
    expect(screen.getByTestId("suggested-event")).toHaveTextContent("The follow-up suggests Approve.");
    await user.click(screen.getByRole("button", { name: "Use it" }));
    expect(screen.getByLabelText("Approve")).toBeChecked();
    expect(screen.queryByRole("button", { name: "Use it" })).toBeNull();
  });
});
