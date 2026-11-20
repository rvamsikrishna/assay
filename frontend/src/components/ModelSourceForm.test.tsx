import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { modelSourceApi } from "../api";
import { ModelSourceForm } from "./ModelSourceForm";

describe("ModelSourceForm", () => {
  it("switches to your Claude Code and tests it", async () => {
    const user = userEvent.setup();
    vi.spyOn(modelSourceApi, "get").mockResolvedValue({ source: "api", api_key_set: false, claude_code_found: true });
    const save = vi
      .spyOn(modelSourceApi, "save")
      .mockResolvedValue({ source: "claude_code", api_key_set: false, claude_code_found: true });
    const test = vi.spyOn(modelSourceApi, "test").mockResolvedValue({
      ok: true,
      models: [{ model: "claude-haiku-5-5", ok: true, error: null }],
    });
    render(<ModelSourceForm version={0} />);
    expect(await screen.findByText("Not set: add it under Credentials below")).toBeInTheDocument();
    expect(screen.getByText("Found")).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: /My Claude Code/ }));
    expect(save).toHaveBeenCalledWith("claude_code");
    await user.click(screen.getByRole("button", { name: "Test" }));
    expect(test).toHaveBeenCalledOnce();
    expect(await screen.findByRole("status")).toHaveTextContent("Working with every model the app uses.");
    expect(screen.getByRole("list", { name: "Models tested" })).toHaveTextContent("claude-haiku-5-5: working");
  });

  it("says why a test failed", async () => {
    const user = userEvent.setup();
    vi.spyOn(modelSourceApi, "get").mockResolvedValue({
      source: "claude_code",
      api_key_set: true,
      claude_code_found: false,
    });
    vi.spyOn(modelSourceApi, "test").mockResolvedValue({
      ok: false,
      models: [
        { model: "claude-haiku-5-5", ok: true, error: null },
        { model: "claude-opus-5-5", ok: false, error: "does not support this model; version 2.1.280 or newer" },
      ],
    });
    render(<ModelSourceForm version={0} />);
    expect(await screen.findByText("Not found on PATH")).toBeInTheDocument();
    expect(screen.getByText("Key set")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /My Claude Code/ })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Test" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Not working with every model:");
    expect(screen.getByRole("list", { name: "Models tested" })).toHaveTextContent(
      "claude-opus-5-5: does not support this model; version 2.1.280 or newer",
    );
  });

  it("shows a failure to load", async () => {
    vi.spyOn(modelSourceApi, "get").mockRejectedValue(new Error("offline"));
    render(<ModelSourceForm version={0} />);
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });
});
