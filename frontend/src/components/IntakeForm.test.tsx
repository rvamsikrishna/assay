import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { intakeApi } from "../api";
import type { IntakeSettings } from "../types";
import { intakeSummary } from "../lib/updates";
import { IntakeForm } from "./IntakeForm";

const OFF: IntakeSettings = {
  enabled: false,
  repos: [],
  owners: ["acme"],
  status: null,
};

describe("IntakeForm", () => {
  it("turns intake on with the repositories listed", async () => {
    const user = userEvent.setup();
    vi.spyOn(intakeApi, "get").mockResolvedValue(OFF);
    const save = vi.spyOn(intakeApi, "save").mockResolvedValue({ ...OFF, enabled: true });
    render(<IntakeForm version={0} />);
    expect(await screen.findByText(/read token for acme/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Only these repositories"), "acme/shop\nacme/warehouse");
    await user.click(screen.getByRole("button", { name: "Save repositories" }));
    expect(save).toHaveBeenLastCalledWith({
      enabled: false,
      repos: ["acme/shop", "acme/warehouse"],
    });
    await user.click(screen.getByRole("checkbox"));
    expect(save).toHaveBeenLastCalledWith({ enabled: true, repos: [] });
    expect(await screen.findByRole("status")).toHaveTextContent("Looking for review requests now.");
  });

  it("shows the last intake, its errors, and a refusal", async () => {
    const user = userEvent.setup();
    vi.spyOn(intakeApi, "get").mockResolvedValue({
      enabled: true,
      repos: ["acme/shop"],
      owners: [],
      status: {
        checked_at: "2026-11-19T10:00:00Z",
        found: 3,
        added: [{ pr_id: 1, run_id: 2, repo: "acme/shop", number: 7 }],
        skipped: { draft: 1, later: 1 },
        errors: ["beta: Bad credentials"],
      },
    });
    vi.spyOn(intakeApi, "save").mockRejectedValue(new Error("'shop' is not a repository as owner/name"));
    render(<IntakeForm version={0} />);
    expect(await screen.findByText(/added acme\/shop#7 \(1 draft, 1 left for the next check\)/)).toBeInTheDocument();
    expect(screen.getByText("beta: Bad credentials")).toBeInTheDocument();
    expect(screen.getByText(/No GitHub read token/)).toBeInTheDocument();
    expect(screen.getByLabelText("Only these repositories")).toHaveValue("acme/shop");
    await user.click(screen.getByRole("checkbox"));
    expect(await screen.findByRole("status")).toHaveTextContent("is not a repository");
  });

  it("shows a failure to load", async () => {
    vi.spyOn(intakeApi, "get").mockRejectedValue(new Error("offline"));
    render(<IntakeForm version={0} />);
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });
});

describe("intakeSummary", () => {
  it("says when nothing was added", () => {
    const text = intakeSummary({
      checked_at: "2026-11-19T10:00:00Z",
      found: 1,
      added: [],
      skipped: {},
      errors: [],
    });
    expect(text).toMatch(/1 request, added none\.$/);
  });
});
