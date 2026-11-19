import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { modelsApi } from "../api";
import type { ModelsView } from "../types";
import { ModelsForm } from "./ModelsForm";

const VIEW: ModelsView = {
  roles: {
    small: { model: "claude-haiku-5-5", default: "claude-haiku-5-5", chosen: false },
    specialist: { model: "claude-sonnet-5-5", default: "claude-sonnet-5-5", chosen: false },
    verifier: { model: "claude-sonnet-5-5", default: "claude-opus-5-5", chosen: true },
  },
  suggestions: ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"],
};

describe("ModelsForm", () => {
  it("shows the defaults and your choices, and saves them", async () => {
    const user = userEvent.setup();
    vi.spyOn(modelsApi, "get").mockResolvedValue(VIEW);
    const save = vi.spyOn(modelsApi, "save").mockResolvedValue(VIEW);
    render(<ModelsForm version={0} />);
    const verifier = await screen.findByLabelText("Verification model");
    expect(verifier).toHaveValue("claude-sonnet-5-5");
    expect(screen.getByLabelText("Small tasks model")).toHaveAttribute("placeholder", "default: claude-haiku-5-5");
    await user.clear(verifier);
    await user.type(screen.getByLabelText("Reviewers model"), "claude-opus-5");
    await user.click(screen.getByRole("button", { name: "Save models" }));
    expect(save).toHaveBeenCalledWith({ small: null, specialist: "claude-opus-5", verifier: null });
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
  });

  it("shows a refusal and a failure to load", async () => {
    const user = userEvent.setup();
    vi.spyOn(modelsApi, "get").mockResolvedValue(VIEW);
    vi.spyOn(modelsApi, "save").mockRejectedValue(new Error("'gpt' is not a Claude model id"));
    const { unmount } = render(<ModelsForm version={0} />);
    await user.click(await screen.findByRole("button", { name: "Save models" }));
    expect(await screen.findByRole("status")).toHaveTextContent("is not a Claude model id");
    unmount();
    vi.spyOn(modelsApi, "get").mockRejectedValue(new Error("offline"));
    render(<ModelsForm version={1} />);
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });
});
