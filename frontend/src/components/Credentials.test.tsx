import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { secretsApi } from "../api";
import type { SecretsView } from "../types";
import { Credentials } from "./Credentials";

const stored: SecretsView = {
  store: "Windows Credential Manager",
  github: [{ owner: "rvamsikrishna", read: "github_pat_****9f2c", write: null, cli: null }],
  anthropic: "sk-ant-****4321",
};

describe("Credentials", () => {
  it("shows what is already in the credential store, masked", async () => {
    vi.spyOn(secretsApi, "list").mockResolvedValue(stored);
    render(<Credentials version={0} />);
    expect(await screen.findByText("Windows Credential Manager")).toBeInTheDocument();
    const owner = screen.getByRole("region", { name: "GitHub tokens for rvamsikrishna" });
    expect(within(owner).getByText("github_pat_****9f2c")).toBeInTheDocument();
    // The write token is not stored yet: a field to add it, nothing to re-enter for the rest.
    const write = within(owner).getByTestId("secret-github-write-rvamsikrishna");
    expect(within(write).getByText("Not set")).toBeInTheDocument();
    expect(within(write).getByLabelText("Write token for rvamsikrishna")).toHaveAttribute("type", "password");
    expect(screen.getByText("sk-ant-****4321")).toBeInTheDocument();
  });

  it("saves a new value and clears the field", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue(stored);
    const save = vi.spyOn(secretsApi, "save").mockResolvedValue({ masked: "github_pat_****beef", warnings: [] });
    render(<Credentials version={0} />);
    const field = await screen.findByLabelText("Write token for rvamsikrishna");
    await user.type(field, "github_pat_new");
    await user.click(within(screen.getByTestId("secret-github-write-rvamsikrishna")).getByRole("button", { name: "Save" }));
    expect(save).toHaveBeenCalledWith("github-write", "github_pat_new", "rvamsikrishna");
    expect(field).toHaveValue("");
  });

  it("tests a stored secret and shows what came back", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue(stored);
    const check = vi.spyOn(secretsApi, "check").mockResolvedValue({
      ok: true,
      results: [{ name: "GitHub read-only token for rvamsikrishna", ok: true, detail: "authenticates as rvamsikrishna" }],
    });
    render(<Credentials version={0} />);
    const read = await screen.findByTestId("secret-github-read-rvamsikrishna");
    await user.click(within(read).getByRole("button", { name: "Test" }));
    expect(check).toHaveBeenCalledWith("github-read", "rvamsikrishna");
    expect(await within(read).findByText("authenticates as rvamsikrishna")).toBeInTheDocument();
  });

  it("asks before removing, and shows why a save was refused", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue(stored);
    const remove = vi.spyOn(secretsApi, "remove").mockResolvedValue({ deleted: true });
    vi.spyOn(secretsApi, "save").mockRejectedValue(new Error("expected an Anthropic API key starting with 'sk-ant-'"));
    render(<Credentials version={0} />);
    const key = await screen.findByTestId("secret-anthropic");
    await user.click(within(key).getByRole("button", { name: "Remove" }));
    expect(remove).not.toHaveBeenCalled();
    await user.click(within(key).getByRole("button", { name: "Remove" }));
    expect(remove).toHaveBeenCalledWith("anthropic", null);

    await user.click(within(key).getByRole("button", { name: "Replace" }));
    await user.type(within(key).getByLabelText("Anthropic API key"), "nope");
    await user.click(within(key).getByRole("button", { name: "Save" }));
    expect(await within(key).findByText(/starting with 'sk-ant-'/)).toBeInTheDocument();
  });

  it("adds the tokens for a new owner", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue({ ...stored, github: [] });
    const save = vi.spyOn(secretsApi, "save").mockResolvedValue({ masked: "x", warnings: [] });
    render(<Credentials version={0} />);
    expect(await screen.findByText("No GitHub tokens yet.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("GitHub owner"), "acme");
    await user.type(screen.getByLabelText("Read-only token for the new owner"), "github_pat_r");
    await user.type(screen.getByLabelText("Write token for the new owner"), "github_pat_w");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(save).toHaveBeenNthCalledWith(1, "github-read", "github_pat_r", "acme");
    expect(save).toHaveBeenNthCalledWith(2, "github-write", "github_pat_w", "acme");
  });
});
