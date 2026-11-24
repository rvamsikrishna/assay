import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { relatedApi } from "../api";
import type { PrBrief, RelatedView } from "../types";
import { Related } from "./Related";

const brief = (id: number, repo: string, current = false): PrBrief => ({
  id,
  repo,
  number: id,
  title: `PR ${id}`,
  url: "",
  head_ref: "pay-7",
  base_ref: "main",
  state: "open",
  verdict: "safe",
  my_status: "analysed",
  is_current: current,
});

const empty: RelatedView = { group: null, suggestions: [], references: [], service_links: [] };

describe("Related", () => {
  it("links a suggested PR", async () => {
    const user = userEvent.setup();
    vi.spyOn(relatedApi, "get").mockResolvedValue({
      ...empty,
      suggestions: [{ pr: brief(9, "acme/ledger"), relation: "cross-service", reasons: ["same ticket PAY-7"] }],
    });
    const link = vi.spyOn(relatedApi, "link").mockResolvedValue({});
    render(<Related prId={1} repo="acme/shop" version={0} />);
    expect(await screen.findByText(/same ticket PAY-7/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Link" }));
    expect(link).toHaveBeenCalledWith([1, 9], "cross-service", "suggested");
  });

  it("shows the group and unlinks", async () => {
    const user = userEvent.setup();
    vi.spyOn(relatedApi, "get").mockResolvedValue({
      ...empty,
      group: { id: 3, relation: "cross-service", formed_by: "suggested", members: [brief(1, "acme/shop", true), brief(9, "acme/ledger")] },
    });
    const leave = vi.spyOn(relatedApi, "leave").mockResolvedValue({});
    render(<Related prId={1} repo="acme/shop" version={0} />);
    expect(await screen.findByText("(this PR)", { exact: false })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /acme\/ledger#9/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Review the feature as a whole" })).toHaveAttribute("href", "/features/3");
    await user.click(screen.getByRole("button", { name: "Unlink this PR" }));
    expect(leave).toHaveBeenCalledWith(1);
  });

  it("maps a reference to the repository behind it", async () => {
    const user = userEvent.setup();
    vi.spyOn(relatedApi, "get").mockResolvedValue({
      ...empty,
      references: [
        {
          kind: "queue",
          value: "order.created",
          path: "app/events.py",
          line: 4,
          mapped: false,
        },
        {
          kind: "http",
          value: "PAYMENTS_URL",
          path: "app/config.py",
          line: 2,
          mapped: true,
        },
      ],
      service_links: [
        {
          id: 5,
          from_repo: "acme/shop",
          to_repo: "acme/payments",
          kind: "http",
          hint: "PAYMENTS_URL",
        },
      ],
    });
    const add = vi.spyOn(relatedApi, "addServiceLink").mockResolvedValue({
      id: 6,
      from_repo: "acme/shop",
      to_repo: "acme/ledger",
      kind: "queue",
      hint: "order.created",
    });
    const remove = vi.spyOn(relatedApi, "deleteServiceLink").mockResolvedValue({});
    render(<Related prId={1} repo="acme/shop" version={0} />);
    expect(await screen.findByText("order.created")).toBeInTheDocument();
    expect(screen.queryByText("PAYMENTS_URL", { selector: ".references .mono" })).toBeNull();
    const map = screen.getByRole("button", { name: "Map" });
    expect(map).toBeDisabled();
    await user.type(screen.getByLabelText("Repository behind order.created"), "acme/ledger");
    await user.click(map);
    expect(add).toHaveBeenCalledWith({ from_repo: "acme/shop", to_repo: "acme/ledger", kind: "queue", hint: "order.created" });
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(remove).toHaveBeenCalledWith(5);
  });

  it("says when nothing is related", async () => {
    vi.spyOn(relatedApi, "get").mockResolvedValue(empty);
    render(<Related prId={1} repo="acme/shop" version={0} />);
    expect(await screen.findByText("Not linked to other pull requests.")).toBeInTheDocument();
  });
});
