import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeDetail } from "../test-fixtures";
import { Overview } from "./Overview";

describe("Overview", () => {
  it("shows why, how and a reading order that opens files", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    render(<Overview detail={makeDetail()} onOpenFile={open} />);
    expect(screen.getByText("Lets clients sort orders.")).toBeInTheDocument();
    expect(screen.getByText("Reads a sort parameter.")).toBeInTheDocument();
    expect(screen.getByRole("listitem")).toHaveTextContent("1api.pyAdds sorting.");
    expect(screen.getByText("Not reviewed: package-lock.json (lock file)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "api.py" }));
    expect(open).toHaveBeenCalledWith("api.py");
  });

  it("lists the code outside the diff that uses what changed", () => {
    const detail = makeDetail({
      snapshot: {
        id: 1,
        head_sha: "a".repeat(40),
        merge_base_sha: "b".repeat(40),
        paths: ["api.py"],
        signals: {},
        stats: {},
        call_sites: [
          {
            symbol: "list_orders",
            defined_in: "api.py",
            total: 1,
            too_common: false,
            hits: [{ path: "routes.py", line: 5, text: "return list_orders(request)" }],
          },
          { symbol: "count_orders", defined_in: "api.py", total: 0, too_common: false, hits: [] },
          { symbol: "value", defined_in: "api.py", total: 99, too_common: true, hits: [] },
        ],
      },
    });
    render(<Overview detail={detail} onOpenFile={vi.fn()} />);
    const section = screen.getByTestId("call-sites");
    expect(section).toHaveTextContent("list_orders (api.py): 1 reference");
    expect(section).toHaveTextContent("routes.py:5 return list_orders(request)");
    expect(section).toHaveTextContent("count_orders (api.py): no references outside the diff");
    expect(section).toHaveTextContent("value (api.py): 99 references, too common to list");
  });

  it("checks the PR against what its description says", () => {
    const base = makeDetail();
    const explanation = base.explanation;
    if (explanation === null) throw new Error("fixture has no explanation");
    const detail = makeDetail({
      explanation: {
        ...explanation,
        claims: [
          { claim: "Sort the orders list", status: "done", where: "api.py" },
          { claim: "Document the parameter", status: "missing", where: "" },
        ],
        beyond: ["Adds a token to config.py."],
      },
    });
    render(<Overview detail={detail} onOpenFile={vi.fn()} />);
    const intent = screen.getByTestId("intent");
    expect(intent).toHaveTextContent("Does it do what it says");
    expect(intent).toHaveTextContent("DoneSort the orders listapi.py");
    expect(intent).toHaveTextContent("MissingDocument the parameter");
    expect(intent).toHaveTextContent("Not mentioned in the description:Adds a token to config.py.");
  });

  it("leaves the check out when there is nothing to say", () => {
    render(<Overview detail={makeDetail()} onOpenFile={vi.fn()} />);
    expect(screen.queryByTestId("intent")).not.toBeInTheDocument();
  });

  it("says why there is no explanation", () => {
    const failed = makeDetail({
      explanation: { why: "", how: "", walkthrough: [], claims: [], beyond: [], error: "rate limited" },
    });
    render(<Overview detail={failed} onOpenFile={vi.fn()} />);
    expect(screen.getByText("No explanation: rate limited")).toBeInTheDocument();
  });

  it("handles runs from before explanations existed", () => {
    render(<Overview detail={makeDetail({ explanation: null })} onOpenFile={vi.fn()} />);
    expect(screen.getByText("This analysis has no explanation. Re-analyse to get one.")).toBeInTheDocument();
  });

  it("waits for a finished assessment", () => {
    render(<Overview detail={makeDetail({ done_run: null })} onOpenFile={vi.fn()} />);
    expect(screen.getByText("No finished assessment yet.")).toBeInTheDocument();
  });
});
