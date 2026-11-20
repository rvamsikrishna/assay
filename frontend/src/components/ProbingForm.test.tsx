import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { probeApi } from "../api";
import type { ProbingSettings } from "../types";
import { ProbingForm } from "./ProbingForm";

const SETTINGS: ProbingSettings = {
  backend: "docker",
  plugins: [
    { kind: "adapter", name: "python", label: "Python", version: "1", source: "built in" },
    { kind: "adapter", name: "go", label: "Go", version: "0.2", source: "assay-probe-go" },
    { kind: "backend", name: "docker", label: "Docker", version: "1", source: "built in", ok: true, detail: "Docker 28.3.3", isolated: true },
    { kind: "backend", name: "local", label: "This machine", version: "1", source: "assay-local", ok: true, detail: "ready", isolated: false },
  ],
  problems: ["rust (assay-probe-rust): ImportError: no module"],
  repos: [
    { id: 1, full_name: "acme/shop", enabled: false },
    { id: 2, full_name: "acme/ledger", enabled: true },
  ],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ProbingForm", () => {
  it("chooses the sandbox, allows repositories and lists plugins", async () => {
    const user = userEvent.setup();
    vi.spyOn(probeApi, "settings").mockResolvedValue(SETTINGS);
    const choose = vi.spyOn(probeApi, "chooseBackend").mockResolvedValue(SETTINGS);
    const allow = vi.spyOn(probeApi, "setRepo").mockResolvedValue({ id: 1, enabled: true });
    render(<ProbingForm version={0} />);
    expect(await screen.findByRole("radio", { name: /Docker Docker 28.3.3/ })).toBeChecked();
    expect(screen.getByText("Not isolated: for tests only.", { exact: false })).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: /This machine/ }));
    expect(choose).toHaveBeenCalledWith("local");
    expect(screen.getByRole("checkbox", { name: "acme/ledger" })).toBeChecked();
    await user.click(screen.getByRole("checkbox", { name: "acme/shop" }));
    expect(allow).toHaveBeenCalledWith(1, true);
    expect(screen.getByText("Go")).toBeInTheDocument();
    expect(screen.getByText("rust (assay-probe-rust): ImportError: no module")).toBeInTheDocument();
  });

  it("shows errors", async () => {
    vi.spyOn(probeApi, "settings").mockRejectedValue(new Error("offline"));
    render(<ProbingForm version={0} />);
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });
});
