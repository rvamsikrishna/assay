import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { api, rulesApi } from "../api";
import { makeFinding } from "../test-fixtures";
import type { DismissalRuleView } from "../types";
import { FindingCard } from "./FindingCard";
import { RuleForm } from "./RuleForm";

const RULE: DismissalRuleView = {
  id: 1,
  repo: "acme/shop",
  repo_id: 1,
  category: "security",
  path_glob: "app/*",
  pattern: null,
  reason: "",
  example_title: "x",
  enabled: true,
  hits: 0,
  last_hit_at: null,
  description: "Security risks findings in app/* in acme/shop",
};

describe("RuleForm", () => {
  it("makes a rule from the finding", async () => {
    const user = userEvent.setup();
    const create = vi.spyOn(rulesApi, "create").mockResolvedValue(RULE);
    const done = vi.fn();
    render(<RuleForm finding={makeFinding({ id: 9 })} onDone={done} onCancel={vi.fn()} />);
    expect(screen.getByLabelText(/Only Security risks findings/)).toBeChecked();
    expect(screen.getByLabelText("Files matching")).toHaveAttribute("placeholder", "*/*");
    await user.click(screen.getByLabelText("In every repository"));
    await user.type(screen.getByLabelText("Files matching"), " app/* ");
    await user.type(screen.getByLabelText("Text in the finding"), "magic");
    await user.type(screen.getByLabelText("Why"), "Legacy code.");
    await user.click(screen.getByRole("button", { name: "Save rule and dismiss" }));
    expect(create).toHaveBeenCalledWith(9, {
      all_repos: true,
      same_category: true,
      path_glob: "app/*",
      pattern: "magic",
      reason: "Legacy code.",
    });
    expect(done).toHaveBeenCalled();
  });

  it("will not save a rule that hides everything, and shows refusals", async () => {
    const user = userEvent.setup();
    vi.spyOn(rulesApi, "create").mockRejectedValue(new Error("narrow the rule"));
    const cancel = vi.fn();
    render(<RuleForm finding={makeFinding({ path: "lib/a/b.py" })} onDone={vi.fn()} onCancel={cancel} />);
    expect(screen.getByLabelText("Files matching")).toHaveAttribute("placeholder", "lib/a/*");
    await user.click(screen.getByLabelText(/Only Security risks findings/));
    expect(screen.getByText(/so it cannot hide everything/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save rule and dismiss" })).toBeDisabled();
    await user.type(screen.getByLabelText("Text in the finding"), "x");
    await user.click(screen.getByRole("button", { name: "Save rule and dismiss" }));
    expect(await screen.findByText("narrow the rule")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(cancel).toHaveBeenCalled();
  });
});

describe("FindingCard with rules", () => {
  it("opens the rule form from an open finding", async () => {
    const user = userEvent.setup();
    vi.spyOn(rulesApi, "create").mockResolvedValue(RULE);
    const changed = vi.fn();
    render(<FindingCard finding={makeFinding()} onChanged={changed} />);
    await user.click(screen.getByRole("button", { name: "Don't raise this here again…" }));
    expect(screen.queryByRole("button", { name: "Don't raise this here again…" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Don't raise this here again…" }));
    await user.click(screen.getByRole("button", { name: "Save rule and dismiss" }));
    expect(changed).toHaveBeenCalled();
  });

  it("says which rule hid a finding, and shows it anyway", async () => {
    const user = userEvent.setup();
    const setState = vi.spyOn(api, "setFindingState").mockResolvedValue({});
    render(
      <FindingCard
        finding={makeFinding({ id: 4, state: "suppressed", rule: { id: 1, description: RULE.description } })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.getByTestId("rule-note")).toHaveTextContent(`Hidden by your rule: ${RULE.description}.`);
    expect(screen.queryByRole("button", { name: "Don't raise this here again…" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show anyway" }));
    expect(setState).toHaveBeenCalledWith(4, "open");
  });

  it("explains a confirmed high finding a rule matched but did not hide", () => {
    render(
      <FindingCard
        finding={makeFinding({ severity: "high", rule: { id: 1, description: RULE.description } })}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.getByTestId("rule-note")).toHaveTextContent("but shown: it was confirmed high.");
  });
});
