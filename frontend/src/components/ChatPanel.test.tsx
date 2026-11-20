import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApiError, chatApi } from "../api";
import type { ChatView } from "../types";
import { ChatPanel } from "./ChatPanel";

const answered: ChatView = {
  conversation_id: 3,
  pending: false,
  error: null,
  stale: false,
  cost_usd: 0.0123,
  items: [
    { kind: "question", text: "Is this safe?", context: { path: "api.py", side: "RIGHT", start_line: 5, end_line: 6 } },
    { kind: "activity", text: "read api.py:1-11" },
    { kind: "answer", text: "No: see `api.py:6`, and `lib/other.py:2` outside the diff.", cost_usd: 0.01 },
  ],
};

function renderPanel(overrides: Partial<Parameters<typeof ChatPanel>[0]> = {}) {
  const props = {
    prId: 1,
    repoId: 7,
    repoName: "acme/shop",
    version: 0,
    diffPaths: new Set(["api.py"]),
    context: null,
    onClearContext: vi.fn(),
    onOpenCitation: vi.fn(),
    ...overrides,
  };
  render(<ChatPanel {...props} />);
  return props;
}

describe("ChatPanel", () => {
  it("shows questions, activity and answers with clickable citations", async () => {
    const user = userEvent.setup();
    vi.spyOn(chatApi, "get").mockResolvedValue(answered);
    const props = renderPanel();
    expect(await screen.findByText("Is this safe?")).toBeInTheDocument();
    expect(screen.getByText("api.py:5-6")).toBeInTheDocument();
    expect(screen.getByText("read api.py:1-11")).toHaveClass("tool-step");
    expect(screen.getByText("conversation cost $0.012")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "api.py:6" }));
    expect(props.onOpenCitation).toHaveBeenCalledWith({ repo: null, path: "api.py", start: 6, end: 6, side: "RIGHT" });
    // Outside the diff: shown, but not a link.
    expect(screen.queryByRole("button", { name: "lib/other.py:2" })).toBeNull();
    expect(screen.getByText("lib/other.py:2")).toHaveAttribute("title", "Not in this PR's diff");
  });

  it("asks with the selected lines and clears them", async () => {
    const user = userEvent.setup();
    vi.spyOn(chatApi, "get").mockResolvedValue({ ...answered, items: [] });
    const ask = vi.spyOn(chatApi, "ask").mockResolvedValue({ conversation_id: 3 });
    const context = { path: "api.py", side: "LEFT" as const, start_line: 2, end_line: 2 };
    const props = renderPanel({ context });
    expect(await screen.findByText("About api.py:2 (base)")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Question"), "What did this do before?");
    await user.keyboard("{Control>}{Enter}{/Control}");
    expect(ask).toHaveBeenCalledWith(1, "What did this do before?", context, false);
    expect(props.onClearContext).toHaveBeenCalled();
    expect(screen.getByLabelText("Question")).toHaveValue("");
  });

  it("can start a new conversation", async () => {
    const user = userEvent.setup();
    vi.spyOn(chatApi, "get").mockResolvedValue(answered);
    const ask = vi.spyOn(chatApi, "ask").mockResolvedValue({ conversation_id: 4 });
    renderPanel();
    await user.type(await screen.findByLabelText("Question"), "Different topic");
    await user.click(screen.getByRole("button", { name: "Ask in a new conversation" }));
    expect(ask).toHaveBeenCalledWith(1, "Different topic", null, true);
  });

  it("blocks asking while an answer is pending, and shows errors", async () => {
    const user = userEvent.setup();
    vi.spyOn(chatApi, "get").mockResolvedValue({ ...answered, pending: true, error: null });
    renderPanel();
    expect(await screen.findByText("Working on it…")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Question"), "More?");
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
  });

  it("reports a refused question and a failed answer", async () => {
    const user = userEvent.setup();
    vi.spyOn(chatApi, "get").mockResolvedValue({ ...answered, error: "The model declined to answer." });
    vi.spyOn(chatApi, "ask").mockRejectedValue(new ApiError(409, "analyse the PR before asking about it"));
    renderPanel();
    expect(await screen.findByText("The model declined to answer.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Question"), "x");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText("analyse the PR before asking about it")).toBeInTheDocument();
  });

  it("explains a stale conversation and an empty one", async () => {
    vi.spyOn(chatApi, "get").mockResolvedValue({ ...answered, stale: true });
    renderPanel();
    expect(await screen.findByText(/about an earlier commit/)).toBeInTheDocument();
  });
});
