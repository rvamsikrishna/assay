import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { CiReport, LinkedIssue } from "../types";
import { CiAndIssues } from "./CiAndIssues";

const FAILED: CiReport = {
  status: "failure",
  total: 3,
  pending: ["build"],
  problem: null,
  failed: [
    {
      name: "tests",
      kind: "check",
      conclusion: "failure",
      url: "https://github.com/acme/shop/runs/1",
      title: "1 test failed",
      summary: "",
      annotations: [
        { path: "api.py", start_line: 6, end_line: 6, level: "failure", title: "test_sort", message: "no such column" },
        { path: "vendor/x.py", start_line: 1, end_line: 3, level: "warning", title: "", message: "slow" },
      ],
    },
  ],
};

const ISSUE: LinkedIssue = {
  repo: "acme/shop",
  number: 12,
  title: "Orders cannot be sorted",
  state: "open",
  url: "https://github.com/acme/shop/issues/12",
  body: "",
  labels: ["bug"],
};

describe("CiAndIssues", () => {
  it("shows failed checks with their annotations and the issues the PR closes", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    render(<CiAndIssues ci={FAILED} issues={[ISSUE]} issuesProblem={null} onOpenFile={open} paths={["api.py"]} />);
    expect(screen.getByText(/checks failed/)).toHaveTextContent("CI: failure, 1 of 3 checks failed, still running: build.");
    expect(screen.getByRole("link", { name: "tests" })).toHaveAttribute("href", "https://github.com/acme/shop/runs/1");
    expect(screen.getByText("test_sort")).toBeInTheDocument();
    // A file in the PR opens in the diff; one outside it is plain text.
    await user.click(screen.getByRole("button", { name: "api.py:6" }));
    expect(open).toHaveBeenCalledWith("api.py");
    expect(screen.queryByRole("button", { name: "vendor/x.py:1-3" })).toBeNull();
    expect(screen.getByText("vendor/x.py:1-3")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "acme/shop#12" })).toHaveAttribute("href", ISSUE.url);
    expect(screen.getByText("bug")).toBeInTheDocument();
  });

  it("shows the end of a failed Actions step's log", async () => {
    const user = userEvent.setup();
    render(
      <CiAndIssues
        ci={{
          ...FAILED,
          pending: [],
          failed: [
            {
              name: "tests / py312",
              kind: "actions",
              conclusion: "failure",
              url: "https://github.com/acme/shop/actions/runs/1/job/11",
              title: "Failed step: Run pytest",
              summary: "",
              annotations: [],
              log: "FAILED tests/test_orders.py::test_sort - KeyError",
            },
          ],
        }}
        issues={[]}
        issuesProblem={null}
        onOpenFile={vi.fn()}
        paths={[]}
      />,
    );
    expect(screen.getByRole("link", { name: "tests / py312" })).toBeInTheDocument();
    expect(screen.getByText(/Failed step: Run pytest/)).toBeInTheDocument();
    await user.click(screen.getByText("End of the failed step's log"));
    expect(screen.getByText("FAILED tests/test_orders.py::test_sort - KeyError")).toBeVisible();
  });

  it("says what could not be read", () => {
    render(
      <CiAndIssues
        ci={{ status: "unknown", total: 0, failed: [], pending: [], problem: "the read token cannot read checks" }}
        issues={[]}
        issuesProblem="the read token cannot read issues"
        onOpenFile={vi.fn()}
        paths={[]}
      />,
    );
    expect(screen.getByText("CI could not be read: the read token cannot read checks.")).toBeInTheDocument();
    expect(screen.getByText("Linked issues could not be read: the read token cannot read issues.")).toBeInTheDocument();
  });

  it("shows nothing for green CI and no issue", () => {
    const { container } = render(
      <CiAndIssues
        ci={{ status: "success", total: 2, failed: [], pending: [], problem: null }}
        issues={[]}
        issuesProblem={null}
        onOpenFile={vi.fn()}
        paths={[]}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("notes a partial read and a check without a link or annotations", () => {
    render(
      <CiAndIssues
        ci={{
          ...FAILED,
          pending: [],
          problem: "annotations of lint could not be read",
          failed: [{ name: "deploy", kind: "status", conclusion: "error", url: "", title: "", summary: "", annotations: [] }],
        }}
        issues={[]}
        issuesProblem={null}
        onOpenFile={vi.fn()}
        paths={[]}
      />,
    );
    expect(screen.getByText("deploy")).toBeInTheDocument();
    expect(screen.getByText("annotations of lint could not be read.")).toBeInTheDocument();
  });
});
