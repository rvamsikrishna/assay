import { describe, expect, it } from "vitest";

import { effortExtras } from "./estimate";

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
