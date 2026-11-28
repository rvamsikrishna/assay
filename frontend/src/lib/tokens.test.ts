import { describe, expect, it } from "vitest";

import type { TokenCounts } from "../types";
import { cachedShare, compactTokens, inOut, NO_TOKENS, remainder, tokenSplit } from "./tokens";

function counts(input: number, output: number, cache_read: number, cache_write: number): TokenCounts {
  return { input, output, cache_read, cache_write, total: input + output + cache_read + cache_write };
}

describe("compactTokens", () => {
  it.each([
    [0, "0"],
    [950, "950"],
    [1000, "1k"],
    [6200, "6.2k"],
    [99_960, "100k"],
    [412_400, "412k"],
    [1_000_000, "1M"],
    [2_410_000, "2.41M"],
    [12_345_678, "12.3M"],
    [150_000_000, "150M"],
  ])("%d reads %s", (n, text) => {
    expect(compactTokens(n)).toBe(text);
  });
});

describe("token summaries", () => {
  const run = counts(184_000, 31_000, 2_100_000, 96_000);

  it("says how much came from the cache", () => {
    expect(cachedShare(run)).toBe(87);
    expect(cachedShare(NO_TOKENS)).toBeNull();
  });

  it("puts the cache in with the input", () => {
    expect(inOut(run)).toBe("2.38M in · 31k out");
    expect(inOut(NO_TOKENS)).toBe("");
  });

  it("names each kind and leaves out the empty ones", () => {
    expect(tokenSplit(run)).toBe("184k new · 2.1M cache read · 96k cache write · 31k out");
    expect(tokenSplit(counts(500, 20, 0, 0))).toBe("500 new · 20 out");
  });

  it("finds what the calls outside the agents used", () => {
    const left = remainder(run, [counts(100_000, 20_000, 2_000_000, 90_000), counts(4000, 1000, 0, 0)]);
    expect(left).toEqual(counts(80_000, 10_000, 100_000, 6000));
    expect(remainder(counts(10, 0, 0, 0), [counts(20, 5, 0, 0)])).toEqual(NO_TOKENS);
  });
});
