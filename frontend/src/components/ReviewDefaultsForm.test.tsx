import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { reviewDefaultsApi } from "../api";
import type { ReviewDefaultsView } from "../types";
import { ReviewDefaultsForm } from "./ReviewDefaultsForm";

const LEVEL = { min_severity: "nit", min_confidence: "speculative", draft_nits: true } as const;

const VIEW: ReviewDefaultsView = {
  instructions: "",
  strictness: "strict",
  effort: "medium",
  checklists: true,
  test_files: false,
  strictness_levels: [
    { ...LEVEL, name: "strict", label: "Strict", description: "Everything." },
    { ...LEVEL, name: "relaxed", label: "Relaxed", description: "Medium and above.", min_severity: "medium" },
  ],
  effort_levels: [
    { name: "medium", label: "Medium", description: "Security and correctness look twice." },
    { name: "auto", label: "Auto", description: "Chosen for each PR." },
  ],
};

describe("ReviewDefaultsForm", () => {
  it("saves each default as it changes", async () => {
    const user = userEvent.setup();
    vi.spyOn(reviewDefaultsApi, "get").mockResolvedValue(VIEW);
    const save = vi.spyOn(reviewDefaultsApi, "save").mockResolvedValue(VIEW);
    render(<ReviewDefaultsForm version={0} />);

    const effort = await screen.findByRole("radiogroup", { name: "Default review effort" });
    expect(within(effort).getByRole("radio", { name: /Medium/ })).toBeChecked();
    // The defaults have no "Use default" option of their own.
    expect(within(effort).queryByRole("radio", { name: /Use default/ })).toBeNull();
    await user.click(within(effort).getByRole("radio", { name: /Auto/ }));
    expect(save).toHaveBeenCalledWith({ effort: "auto" });

    const strictness = screen.getByRole("radiogroup", { name: "Default strictness" });
    await user.click(within(strictness).getByRole("radio", { name: /Relaxed/ }));
    expect(save).toHaveBeenCalledWith({ strictness: "relaxed" });

    await user.click(screen.getByRole("checkbox", { name: "Use language checklists" }));
    expect(save).toHaveBeenCalledWith({ checklists: false });
    await user.click(screen.getByRole("checkbox", { name: "Review test and spec files" }));
    expect(save).toHaveBeenCalledWith({ test_files: true });
  });

  it("saves the instructions for every repository", async () => {
    const user = userEvent.setup();
    vi.spyOn(reviewDefaultsApi, "get").mockResolvedValue(VIEW);
    const save = vi.spyOn(reviewDefaultsApi, "save").mockResolvedValue(VIEW);
    render(<ReviewDefaultsForm version={0} />);
    const button = await screen.findByRole("button", { name: "Save default instructions" });
    expect(button).toBeDisabled();
    await user.type(screen.getByLabelText("Instructions for every repository"), "Flag raw SQL.");
    await user.click(button);
    expect(save).toHaveBeenCalledWith({ instructions: "Flag raw SQL." });
    expect(await screen.findByRole("status")).toHaveTextContent("Saved. The next analysis uses them.");
  });
});
