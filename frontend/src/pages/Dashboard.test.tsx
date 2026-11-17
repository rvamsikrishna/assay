import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { makeDetail } from "../test-fixtures";
import { Dashboard } from "./Dashboard";

const row = { ...makeDetail().pr, run: makeDetail().done_run };

describe("Dashboard", () => {
  it("lists PRs and filters them", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([row, { ...row, id: 2, title: "Other change", repo: "acme/web" }]);
    render(<Dashboard version={0} />);
    expect(await screen.findByText("Sortable orders")).toBeInTheDocument();
    expect(screen.getAllByText("Needs a careful look", { selector: ".badge" })).toHaveLength(2);
    await user.type(screen.getByLabelText("Filter"), "web");
    expect(screen.queryByText("Sortable orders")).toBeNull();
    expect(screen.getByText("Other change")).toBeInTheDocument();
  });

  it("adds several URLs at once and shows the ones it could not parse", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "listPrs").mockResolvedValue([]);
    const add = vi.spyOn(api, "addPrs").mockResolvedValue({
      added: [{ pr_id: 1, run_id: 1 }],
      errors: [{ url: "nope", error: "not a pull request URL" }],
    });
    render(<Dashboard version={0} />);
    await user.type(screen.getByLabelText("Pull request URLs"), "https://github.com/o/r/pull/1\nnope");
    await user.click(screen.getByRole("button", { name: "Analyse" }));
    expect(add).toHaveBeenCalledWith(["https://github.com/o/r/pull/1", "nope"]);
    expect(await screen.findByText("nope: not a pull request URL")).toBeInTheDocument();
  });
});
