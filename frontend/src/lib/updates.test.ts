import { describe, expect, it } from "vitest";

import { makeUpdate } from "../test-fixtures";
import { rangeDiffSummary, updateLabel, updateSentence } from "./updates";

describe("update labels", () => {
  it("names each kind of change", () => {
    expect(updateLabel(makeUpdate())).toBe("2 new commits");
    expect(updateLabel(makeUpdate({ commit_count: 1 }))).toBe("1 new commit");
    expect(updateLabel(makeUpdate({ commit_count: 50, commit_count_capped: true }))).toBe("50 new commits+");
    expect(updateLabel(makeUpdate({ kind: "force_push" }))).toBe("Force-pushed");
    expect(updateLabel(makeUpdate({ kind: "retargeted" }))).toBe("Retargeted");
  });

  it("explains the change in one sentence", () => {
    expect(updateSentence(makeUpdate())).toBe("2 new commits since this analysis: 1 file in the PR changes differently.");
    expect(updateSentence(makeUpdate({ base_moved: true, file_count: 3 }))).toBe(
      "2 new commits since this analysis, including the base branch merged in: 3 files in the PR change differently.",
    );
    expect(updateSentence(makeUpdate({ kind: "force_push", file_count: 0 }))).toBe(
      "The branch was rewritten (rebased or force-pushed) since this analysis: no file in the PR changes differently.",
    );
    expect(updateSentence(makeUpdate({ kind: "retargeted", to_base_ref: "release" }))).toBe(
      "The PR now merges into release instead of main: 1 file in the PR changes differently.",
    );
    expect(updateSentence(makeUpdate({ kind: "retargeted", from_base_ref: null, to_base_ref: null }))).toBe(
      "The PR now merges into another branch instead of its old base: 1 file in the PR changes differently.",
    );
    expect(updateSentence(makeUpdate({ commit_count_capped: true }))).toMatch(/^2 new commits or more/);
  });

  it("summarises a range-diff", () => {
    expect(rangeDiffSummary({ unchanged: 3, changed: 1, added: 0, removed: 2 })).toBe(
      "Commits: 3 unchanged, 1 changed, 2 removed",
    );
    expect(rangeDiffSummary({ unchanged: 0, changed: 0, added: 0, removed: 0 })).toBe("No commits to pair");
  });
});
