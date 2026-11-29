import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { modelsApi, repoModelsApi } from "../api";
import type { ModelsView, RepoModelsView } from "../types";
import { ModelsForm, RepoModelsForm } from "./ModelsForm";

const VIEW: ModelsView = {
  roles: {
    small: { model: "claude-haiku-5-5", default: "claude-haiku-5-5", chosen: false },
    specialist: { model: "claude-sonnet-5-5", default: "claude-sonnet-5-5", chosen: false },
    combined: { model: "claude-sonnet-5-5", default: "claude-sonnet-5-5", chosen: false },
    verifier: { model: "claude-sonnet-5-5", default: "claude-opus-5-5", chosen: true },
    advisor: { model: "", default: "", chosen: false },
    deep: { model: "claude-opus-5-5", default: "claude-opus-5-5", chosen: false },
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
    const small = screen.getByLabelText("Small tasks model");
    expect(small).toHaveValue("");
    expect(screen.getByRole("option", { name: "Default · claude-haiku-5-5" })).toBeInTheDocument();
    // Back to the default, and a model that is not in the list, typed.
    await user.selectOptions(verifier, "");
    // No advisor unless one is picked.
    const advisor = screen.getByLabelText("Verification advisor model");
    expect(advisor).toHaveValue("");
    expect(screen.getByRole("option", { name: "None" })).toBeInTheDocument();
    await user.selectOptions(advisor, "claude-opus-5-5");
    await user.selectOptions(screen.getByLabelText("Reviewers model"), "__other");
    await user.type(screen.getByLabelText("Reviewers model ID"), "claude-opus-5");
    await user.click(screen.getByRole("button", { name: "Save models" }));
    expect(save).toHaveBeenCalledWith({
      small: null,
      specialist: "claude-opus-5",
      combined: null,
      verifier: null,
      advisor: "claude-opus-5-5",
      deep: null,
    });
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
  });

  it("shows a typed model as Other, and a model equal to its default as Default", async () => {
    vi.spyOn(modelsApi, "get").mockResolvedValue({
      ...VIEW,
      roles: {
        ...VIEW.roles,
        small: { model: "claude-haiku-5-5", default: "claude-haiku-5-5", chosen: true },
        specialist: { model: "claude-sonnet-4-9", default: "claude-sonnet-5-5", chosen: true },
      },
    });
    render(<ModelsForm version={0} />);
    expect(await screen.findByLabelText("Small tasks model")).toHaveValue("");
    expect(screen.getByLabelText("Reviewers model")).toHaveValue("__other");
    expect(screen.getByLabelText("Reviewers model ID")).toHaveValue("claude-sonnet-4-9");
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

const REPO_VIEW: RepoModelsView = {
  roles: {
    specialist: { model: "claude-opus-5-5", default: "claude-sonnet-5-5", chosen: true },
    combined: { model: "claude-sonnet-5-5", default: "claude-sonnet-5-5", chosen: false },
    deep: { model: "claude-opus-5-5", default: "claude-sonnet-5-5", chosen: false },
    verifier: { model: "claude-opus-5-5", default: "claude-opus-5-5", chosen: false },
    advisor: { model: "", default: "", chosen: false },
  },
  suggestions: ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"],
};

describe("RepoModelsForm", () => {
  it("follows Settings > Models until the repository picks its own", async () => {
    const user = userEvent.setup();
    vi.spyOn(repoModelsApi, "get").mockResolvedValue(REPO_VIEW);
    const save = vi.spyOn(repoModelsApi, "save").mockResolvedValue(REPO_VIEW);
    render(<RepoModelsForm repoId={7} version={0} />);
    const reviewers = await screen.findByLabelText("Reviewers model");
    expect(reviewers).toHaveValue("claude-opus-5-5");
    // Small tasks are the same for every repository.
    expect(screen.queryByLabelText("Small tasks model")).toBeNull();
    const verifier = screen.getByLabelText("Verification model");
    expect(verifier).toHaveValue("");
    expect(screen.getByRole("option", { name: "Use default · claude-opus-5-5" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Use default · None" })).toBeInTheDocument();
    await user.selectOptions(reviewers, "");
    await user.selectOptions(verifier, "claude-sonnet-5-5");
    await user.click(screen.getByRole("button", { name: "Save repository models" }));
    expect(save).toHaveBeenCalledWith(7, {
      specialist: null,
      combined: null,
      deep: null,
      verifier: "claude-sonnet-5-5",
      advisor: null,
    });
    expect(await screen.findByRole("status")).toHaveTextContent("Saved. The next analysis of this repository uses them.");
  });
});
