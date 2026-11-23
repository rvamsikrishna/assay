import { describe, expect, it } from "vitest";

import { effortExtras, groupsNote } from "./estimate";

describe("effortExtras", () => {
  it("names the plan and the second rounds, or nothing", () => {
    expect(effortExtras({})).toBe("");
    expect(effortExtras({ plan: false, second_rounds: 0 })).toBe("");
    expect(effortExtras({ plan: true, second_rounds: 2 })).toBe(
      " Includes a review plan and a second round for 2 agents (review effort).",
    );
    expect(effortExtras({ second_rounds: 1 })).toBe(" Includes a second round for 1 agent (review effort).");
  });
});

describe("groupsNote", () => {
  it("says a large PR is reviewed in groups, or nothing", () => {
    expect(groupsNote({})).toBe("");
    expect(groupsNote({ groups: 1 })).toBe("");
    expect(groupsNote({ groups: 4 })).toBe(" Too large for one review: reviewed in 4 groups, so each agent runs 4 times.");
    expect(groupsNote({ groups: 3, grouping: true })).toBe(
      " Too large for one review: reviewed in 3 groups, grouped with one small model call, so each agent runs 3 times.",
    );
  });
});
