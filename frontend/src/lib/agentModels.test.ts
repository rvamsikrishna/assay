import { describe, expect, it } from "vitest";

import { modelNote, withOwnModel } from "./agentModels";

const facts = {
  default_model: "claude-sonnet-5-5",
  combined_model: "claude-sonnet-5-5",
  input_prices: { "claude-sonnet-5-5": 2, "claude-opus-5-5": 4, "claude-haiku-5-5": 0.1 },
  combines: true,
};

describe("modelNote", () => {
  it("says nothing for the default model", () => {
    expect(modelNote({ together_at: [] }, null, facts)).toBeNull();
    expect(modelNote({ together_at: [] }, "claude-sonnet-5-5", facts)).toBeNull();
  });

  it("names the cache and the price of a dearer model", () => {
    expect(modelNote({ together_at: [] }, "claude-opus-5-5", facts)).toBe(
      "On its own it cannot reuse the copy of the PR the other reviewers cached on claude-sonnet-5-5, so each review writes it again, and its tokens cost 2× as much.",
    );
  });

  it("leaves the price out for a cheaper model", () => {
    expect(modelNote({ together_at: [] }, "claude-haiku-5-5", facts)).toMatch(/writes it again\.$/);
  });

  it("says where the agent's own model is not used", () => {
    expect(modelNote({ together_at: ["low", "medium"] }, "claude-opus-5-5", facts)).toMatch(
      /^At low and medium effort this agent is asked together with others on claude-sonnet-5-5, so claude-opus-5-5 is used only at the other levels\. On its own/,
    );
    // With combining turned off, every agent is asked on its own.
    expect(modelNote({ together_at: ["low"] }, "claude-opus-5-5", { ...facts, combines: false })).toMatch(/^On its own/);
  });

  it("gives a ratio that is not whole with one decimal", () => {
    const prices = { ...facts.input_prices, "claude-opus-5": 5 };
    expect(modelNote({ together_at: [] }, "claude-opus-5", { ...facts, input_prices: prices })).toMatch(/cost 2\.5× as much\.$/);
  });
});

describe("withOwnModel", () => {
  it("counts agents off the default model", () => {
    const agents = [{ model: null }, { model: "claude-opus-5-5" }, { model: "claude-sonnet-5-5" }, { model: "" }];
    expect(withOwnModel(agents, "claude-sonnet-5-5")).toBe(1);
  });
});
