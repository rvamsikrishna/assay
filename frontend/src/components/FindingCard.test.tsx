import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api } from "../api";
import * as hooks from "../lib/hooks";
import { makeFinding } from "../test-fixtures";
import { FindingAnnotation, FindingCard } from "./FindingCard";

describe("FindingCard", () => {
  it("shows the finding and its location", async () => {
    const user = userEvent.setup();
    const show = vi.fn();
    const finding = makeFinding();
    render(<FindingCard finding={finding} onChanged={vi.fn()} onShowInDiff={show} />);
    expect(screen.getByText("Callers can inject SQL.")).toBeInTheDocument();
    expect(screen.getByText("allow-list").tagName).toBe("STRONG");
    expect(screen.getByText("sort comes from the query string")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "api.py:6" }));
    expect(show).toHaveBeenCalledWith(finding);
  });

  it("marks how a finding changed since the last analysis", () => {
    const { rerender } = render(<FindingCard finding={makeFinding({ change: "new" })} onChanged={vi.fn()} />);
    expect(screen.getByText("new")).toHaveAttribute("title", "Not raised by the analysis before this one");
    rerender(
      <FindingCard
        finding={makeFinding({ change: "still_open", change_reason: "re-checked after new commits: still there" })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.getByText("still open")).toBeInTheDocument();
    expect(screen.getByText("re-checked after new commits: still there")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Dismiss" })).toBeInTheDocument();
  });

  it("cannot dismiss a fixed finding", () => {
    render(
      <FindingCard
        finding={makeFinding({ state: "fixed", change: "fixed", change_reason: "the query uses an allow-list" })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.getByText("fixed")).toBeInTheDocument();
    expect(screen.getByText("the query uses an allow-list")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
  });

  it("collapses speculative findings and flags unanchored ones", () => {
    render(
      <FindingCard
        finding={makeFinding({ confidence: "speculative", anchor_status: "unanchored", in_diff: false })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.queryByText("Callers can inject SQL.")).toBeNull();
    expect(screen.getByText(/Unanchored: quoted code not found/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "SQL injection through sort" })).toHaveAttribute("aria-expanded", "false");
  });

  it("dismisses and reopens", async () => {
    const user = userEvent.setup();
    const spy = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    const onChanged = vi.fn();
    const { rerender } = render(<FindingCard finding={makeFinding()} onChanged={onChanged} />);
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(spy).toHaveBeenLastCalledWith(1, "dismissed");
    rerender(<FindingCard finding={makeFinding({ state: "dismissed" })} onChanged={onChanged} />);
    await user.click(screen.getByRole("button", { name: "Reopen" }));
    expect(spy).toHaveBeenLastCalledWith(1, "open");
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it("reports failures", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "setFindingState").mockRejectedValue(new Error("offline"));
    render(<FindingCard finding={makeFinding()} onChanged={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });

  it("shows the verifier's decision, its evidence and a re-rated severity", () => {
    const finding = makeFinding({
      severity: "critical",
      confidence: "confirmed",
      verification: {
        status: "confirmed",
        notes: "Nothing validates sort.",
        original_severity: "high",
        evidence: [{ path: "api.py", version: "head", start_line: 6, end_line: 6, quote: "query = f\"...\"" }],
      },
    });
    const { container } = render(<FindingCard finding={finding} onChanged={vi.fn()} />);
    expect(screen.getByText("Verifier confirmed")).toBeInTheDocument();
    expect(screen.getByText("Nothing validates sort.")).toBeInTheDocument();
    expect(container.querySelector(".verification .evidence-quote")).toHaveTextContent("api.py:6");
    expect(screen.getByText("was high")).toBeInTheDocument();
  });

  it("says why a refuted finding was kept, before the verifier's reasoning", () => {
    const kept = makeFinding({
      verification: {
        status: "plausible",
        notes: "The lock is held by the caller.",
        subject: "concurrency",
        verifier_said: "refuted",
        kept: "Kept: refutations are not accepted for concurrency findings.",
      },
    });
    const { unmount } = render(<FindingCard finding={kept} onChanged={vi.fn()} />);
    expect(screen.getByText("Verifier plausible")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Kept: refutations are not accepted for concurrency findings. The verifier said refuted: The lock is held by the caller.",
      ),
    ).toBeInTheDocument();
    unmount();
    // Without notes the rule still shows; older records without the keys show their notes alone.
    render(<FindingCard finding={makeFinding({ verification: { ...kept.verification, notes: "" } })} onChanged={vi.fn()} />);
    expect(
      screen.getByText("Kept: refutations are not accepted for concurrency findings. The verifier said refuted."),
    ).toBeInTheDocument();
  });

  it("reopens a finding the verifier rejected", async () => {
    const user = userEvent.setup();
    const spy = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    const finding = makeFinding({ state: "rejected", verification: { status: "refuted", notes: "Guarded." } });
    render(<FindingCard finding={finding} onChanged={vi.fn()} />);
    expect(screen.getByText("rejected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Reopen" }));
    expect(spy).toHaveBeenLastCalledWith(1, "open");
  });

  it("says when screening set a finding aside, not the verifier", () => {
    const finding = makeFinding({
      state: "rejected",
      verification: { status: "refuted", method: "screen", notes: "The loop was unbounded before this PR." },
    });
    render(<FindingCard finding={finding} onChanged={vi.fn()} />);
    expect(screen.getByText("Set aside: there before this PR")).toBeInTheDocument();
    expect(screen.queryByText("Verifier refuted")).not.toBeInTheDocument();
    expect(screen.getByText("The loop was unbounded before this PR.")).toBeInTheDocument();
  });

  it("shows a contract finding's other side and links to that PR", async () => {
    const user = userEvent.setup();
    const go = vi.spyOn(hooks, "navigate").mockImplementation(() => undefined);
    const finding = makeFinding({
      category: "breaking",
      related: {
        repo: "acme/ledger",
        pr_id: 7,
        number: 9,
        path: "ledger/consumer.py",
        start_line: 2,
        end_line: 2,
        quote: "return event['total']",
        anchored: false,
        in_diff: true,
        fix_in: "other",
      },
    });
    render(<FindingCard finding={finding} onChanged={vi.fn()} />);
    const side = screen.getByTestId("other-side");
    expect(side).toHaveTextContent("Other side: acme/ledger#9 ledger/consumer.py:2");
    expect(side).toHaveTextContent("the fix most likely belongs in that PR; the quoted code was not found there");
    await user.click(screen.getByRole("link", { name: "acme/ledger#9" }));
    expect(go).toHaveBeenCalledWith("/prs/7");
  });

  it("marks findings outside the diff", () => {
    render(<FindingCard finding={makeFinding({ in_diff: false })} onChanged={vi.fn()} />);
    expect(screen.getByText(/outside the diff/)).toBeInTheDocument();
  });
});

describe("FindingAnnotation", () => {
  it("dismisses a finding from its line and tells the diff", async () => {
    const user = userEvent.setup();
    const setState = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    const changed = vi.fn();
    const dismissedHere = vi.fn();
    const finding = makeFinding({ title: "Sort injected" });
    render(<FindingAnnotation finding={finding} onChanged={changed} onDismissedHere={dismissedHere} />);
    await user.click(screen.getByRole("button", { name: "Dismiss: Sort injected" }));
    expect(setState).toHaveBeenCalledWith(finding.id, "dismissed");
    expect(dismissedHere).toHaveBeenCalledWith(finding.id, true);
    expect(changed).toHaveBeenCalled();
  });

  it("offers Undo once dismissed, and shows a failure", async () => {
    const user = userEvent.setup();
    const setState = vi.spyOn(api, "setFindingState").mockRejectedValueOnce(new Error("offline")).mockResolvedValue({});
    const dismissedHere = vi.fn();
    const finding = makeFinding({ title: "Sort injected", state: "dismissed" });
    render(<FindingAnnotation finding={finding} onChanged={vi.fn()} onDismissedHere={dismissedHere} />);
    expect(screen.getByText("Dismissed")).toBeInTheDocument();
    const undo = screen.getByRole("button", { name: "Undo dismissing: Sort injected" });
    await user.click(undo);
    expect(await screen.findByText("offline")).toBeInTheDocument();
    expect(dismissedHere).not.toHaveBeenCalled();
    await user.click(undo);
    expect(setState).toHaveBeenLastCalledWith(finding.id, "open");
    expect(dismissedHere).toHaveBeenCalledWith(finding.id, false);
  });

  it("shortlists a finding from its line, and drops it again", async () => {
    const user = userEvent.setup();
    const shortlist = vi.spyOn(api, "shortlistFinding").mockResolvedValue({ id: 1, shortlisted: true });
    const changed = vi.fn();
    const finding = makeFinding({ title: "Sort injected" });
    const { rerender } = render(<FindingAnnotation finding={finding} onChanged={changed} />);
    const button = screen.getByRole("button", { name: "Shortlist for the review: Sort injected" });
    expect(button).toHaveAttribute("aria-pressed", "false");
    await user.click(button);
    expect(shortlist).toHaveBeenCalledWith(finding.id, true);
    expect(changed).toHaveBeenCalled();
    rerender(<FindingAnnotation finding={{ ...finding, shortlisted: true }} onChanged={changed} />);
    expect(screen.getByTestId(`finding-${String(finding.id)}`)).toHaveClass("is-shortlisted");
    const on = screen.getByRole("button", { name: "Shortlist for the review: Sort injected" });
    expect(on).toHaveAttribute("aria-pressed", "true");
    expect(on).toHaveTextContent("Shortlisted");
    shortlist.mockRejectedValueOnce(new Error("offline"));
    await user.click(on);
    expect(shortlist).toHaveBeenLastCalledWith(finding.id, false);
    expect(await screen.findByText("offline")).toBeInTheDocument();
  });

  it("shortlists from the card, but not once dismissed", () => {
    const { rerender } = render(<FindingCard finding={makeFinding({ title: "Sort injected" })} onChanged={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Shortlist for the review: Sort injected" })).toBeInTheDocument();
    rerender(<FindingCard finding={makeFinding({ title: "Sort injected", state: "dismissed" })} onChanged={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Shortlist for the review: Sort injected" })).toBeNull();
  });
});
