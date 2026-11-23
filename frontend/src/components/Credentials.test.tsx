import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { secretsApi } from "../api";
import type { GitHubCliStatus, GitHubOwnerSecrets, SecretsView } from "../types";
import { Credentials } from "./Credentials";

const stored: SecretsView = {
  store: "Windows Credential Manager",
  github: [{ owner: "rvamsikrishna", read: "github_pat_****9f2c", write: null, cli: null }],
  anthropic: "sk-ant-****4321",
};

const gh: GitHubCliStatus = {
  available: true,
  version: "2.85.0",
  accounts: [
    { login: "Personal", active: false, ok: true, scopes: ["gist", "read:org", "repo"] },
    { login: "work-account", active: true, ok: true, scopes: ["repo"] },
    { login: "gone", active: false, ok: false, scopes: [] },
  ],
  error: null,
};

const linkedAcme: GitHubOwnerSecrets = {
  owner: "acme",
  read: null,
  write: null,
  cli: { account: "personal", post: true },
};

const linked: SecretsView = { ...stored, github: [linkedAcme] };

describe("Credentials", () => {
  beforeEach(() => {
    vi.spyOn(secretsApi, "githubCli").mockResolvedValue(gh);
  });

  it("shows what is already in the credential store, masked", async () => {
    vi.spyOn(secretsApi, "list").mockResolvedValue(stored);
    render(<Credentials version={0} />);
    expect(await screen.findByText("Windows Credential Manager")).toBeInTheDocument();
    const owner = screen.getByRole("region", { name: "GitHub access for rvamsikrishna" });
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
    expect(await screen.findByText("No GitHub owners yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Paste tokens" }));
    await user.type(screen.getByLabelText("GitHub owner"), "acme");
    await user.type(screen.getByLabelText("Read-only token for the new owner"), "github_pat_r");
    await user.type(screen.getByLabelText("Write token for the new owner"), "github_pat_w");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(save).toHaveBeenNthCalledWith(1, "github-read", "github_pat_r", "acme");
    expect(save).toHaveBeenNthCalledWith(2, "github-write", "github_pat_w", "acme");
  });

  it("shows an owner linked to gh, tests it, and changes posting", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue(linked);
    const check = vi
      .spyOn(secretsApi, "check")
      .mockResolvedValueOnce({ ok: true, results: [{ name: "read", ok: true, detail: "authenticates as Personal" }] })
      .mockResolvedValueOnce({ ok: true, results: [{ name: "write", ok: true, detail: "scopes: repo" }] });
    const link = vi.spyOn(secretsApi, "linkGithubCli").mockResolvedValue(linkedAcme);
    render(<Credentials version={0} />);
    const card = await screen.findByRole("region", { name: "GitHub access for acme" });
    expect(within(card).getByText("personal")).toBeInTheDocument();
    expect(card).toHaveTextContent("Reads through the GitHub CLI. Posts through the GitHub CLI.");
    // No paste fields: gh covers both roles.
    expect(within(card).queryByTestId("secret-github-read-acme")).not.toBeInTheDocument();
    expect(within(card).queryByTestId("secret-github-write-acme")).not.toBeInTheDocument();

    await user.click(within(card).getByRole("button", { name: "Test" }));
    expect(check).toHaveBeenNthCalledWith(1, "github-read", "acme");
    expect(check).toHaveBeenNthCalledWith(2, "github-write", "acme");
    expect(await within(card).findByText("Posting: scopes: repo")).toBeInTheDocument();
    expect(within(card).getByText("Reading: authenticates as Personal")).toBeInTheDocument();

    await user.click(within(card).getByLabelText("Post reviews as personal"));
    expect(link).toHaveBeenCalledWith("acme", "personal", false);
  });

  it("names the stored token where one overrides gh", async () => {
    vi.spyOn(secretsApi, "list").mockResolvedValue({
      ...stored,
      github: [{ owner: "acme", read: "github_pat_****9f2c", write: null, cli: { account: "personal", post: false } }],
    });
    render(<Credentials version={0} />);
    const card = await screen.findByRole("region", { name: "GitHub access for acme" });
    expect(card).toHaveTextContent("Reads with the stored token. Posting is off; tick below or add a write token.");
    expect(within(card).getByTestId("secret-github-read-acme")).toHaveTextContent("github_pat_****9f2c");
    expect(within(card).queryByTestId("secret-github-write-acme")).not.toBeInTheDocument();
    expect(within(card).getByLabelText("Post reviews as personal")).not.toBeChecked();
  });

  it("asks before disconnecting gh", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue(linked);
    const unlink = vi.spyOn(secretsApi, "unlinkGithubCli").mockResolvedValue({ deleted: true });
    render(<Credentials version={0} />);
    const card = await screen.findByRole("region", { name: "GitHub access for acme" });
    await user.click(within(card).getByRole("button", { name: "Disconnect" }));
    expect(unlink).not.toHaveBeenCalled();
    expect(card).toHaveTextContent("Stop using gh for acme?");
    await user.click(within(card).getByRole("button", { name: "Disconnect" }));
    expect(unlink).toHaveBeenCalledWith("acme");
  });

  it("connects owners through a gh account", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue(linked);
    const owners = vi.spyOn(secretsApi, "githubCliOwners").mockResolvedValue({ owners: ["Personal", "acme", "labs"] });
    const link = vi.spyOn(secretsApi, "linkGithubCli").mockResolvedValue(linkedAcme);
    render(<Credentials version={0} />);
    const account = await screen.findByLabelText("GitHub CLI account");
    expect(screen.getByRole("option", { name: "work-account (gh's active account)" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /gone \(signed out/ })).toBeDisabled();
    await user.selectOptions(account, "Personal");
    expect(owners).toHaveBeenCalledWith("Personal");

    // acme is linked already; nothing is ticked until the user chooses.
    expect(await screen.findByRole("checkbox", { name: /acme/ })).toBeDisabled();
    const connect = screen.getByRole("button", { name: "Connect" });
    expect(connect).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: "labs" }));
    await user.click(screen.getByRole("checkbox", { name: "Personal" }));
    await user.click(connect);
    expect(link).toHaveBeenNthCalledWith(1, "labs", "Personal", true);
    expect(link).toHaveBeenNthCalledWith(2, "Personal", "Personal", true);
  });

  it("connects read-only when posting is unticked", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue({ ...stored, github: [] });
    vi.spyOn(secretsApi, "githubCliOwners").mockResolvedValue({ owners: ["Personal"] });
    const link = vi.spyOn(secretsApi, "linkGithubCli").mockResolvedValue(linkedAcme);
    render(<Credentials version={0} />);
    await user.selectOptions(await screen.findByLabelText("GitHub CLI account"), "Personal");
    await user.click(await screen.findByRole("checkbox", { name: "Personal" }));
    await user.click(screen.getByRole("checkbox", { name: "Post reviews as Personal" }));
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(link).toHaveBeenCalledWith("Personal", "Personal", false);
  });

  it("warns about a login without the repo scope", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue({ ...stored, github: [] });
    vi.spyOn(secretsApi, "githubCli").mockResolvedValue({
      ...gh,
      accounts: [{ login: "narrow", active: true, ok: true, scopes: ["gist"] }],
    });
    vi.spyOn(secretsApi, "githubCliOwners").mockResolvedValue({ owners: ["narrow"] });
    render(<Credentials version={0} />);
    await user.selectOptions(await screen.findByLabelText("GitHub CLI account"), "narrow");
    expect(await screen.findByText(/no repo scope/)).toBeInTheDocument();
  });

  it("explains a missing gh, and checks again", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue({ ...stored, github: [] });
    const status = vi
      .spyOn(secretsApi, "githubCli")
      .mockResolvedValueOnce({ available: false, version: null, accounts: [], error: "GitHub CLI (gh) is not installed" })
      .mockResolvedValueOnce({ ...gh, accounts: [] });
    render(<Credentials version={0} />);
    expect(await screen.findByText("GitHub CLI (gh) is not installed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Check again" }));
    expect(await screen.findByText(/not signed in to github.com/)).toBeInTheDocument();
    expect(status).toHaveBeenCalledTimes(2);
  });

  it("shows why gh could not list an account's owners", async () => {
    const user = userEvent.setup();
    vi.spyOn(secretsApi, "list").mockResolvedValue({ ...stored, github: [] });
    vi.spyOn(secretsApi, "githubCliOwners").mockRejectedValue(new Error("gh holds no login for Personal"));
    render(<Credentials version={0} />);
    await user.selectOptions(await screen.findByLabelText("GitHub CLI account"), "Personal");
    expect(await screen.findByText("gh holds no login for Personal")).toBeInTheDocument();
  });
});
