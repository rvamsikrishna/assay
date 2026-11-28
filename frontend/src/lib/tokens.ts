import type { TokenCounts } from "../types";

/** A token count in a few characters: 950, 6.2k, 412k, 2.41M. */
export function compactTokens(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) {
    const k = n / 1000;
    return `${k < 100 ? trim(k.toFixed(1)) : Math.round(k)}k`;
  }
  const m = n / 1_000_000;
  return `${trim(m < 10 ? m.toFixed(2) : m < 100 ? m.toFixed(1) : m.toFixed(0))}M`;
}

function trim(fixed: string): string {
  return fixed.includes(".") ? fixed.replace(/\.?0+$/, "") : fixed;
}

/** The share of all tokens that were read from the cache, as a whole percent; null with none. */
export function cachedShare(counts: TokenCounts): number | null {
  return counts.total > 0 ? Math.round((counts.cache_read / counts.total) * 100) : null;
}

/** Input with the cache in it, and output: "412k in · 6.2k out". Empty when nothing was used. */
export function inOut(counts: TokenCounts): string {
  if (counts.total === 0) return "";
  const input = counts.input + counts.cache_read + counts.cache_write;
  return `${compactTokens(input)} in · ${compactTokens(counts.output)} out`;
}

/** Each kind on its own: "184k new · 2.1M cache read · 96k cache write · 31k out". */
export function tokenSplit(counts: TokenCounts): string {
  const parts = [
    [counts.input, "new"],
    [counts.cache_read, "cache read"],
    [counts.cache_write, "cache write"],
    [counts.output, "out"],
  ] as const;
  return parts
    .filter(([n]) => n > 0)
    .map(([n, label]) => `${compactTokens(n)} ${label}`)
    .join(" · ");
}

/** What the calls outside the agents used: the run's counts less the agents', never below zero. */
export function remainder(total: TokenCounts, parts: TokenCounts[]): TokenCounts {
  const left = (key: keyof TokenCounts): number => Math.max(0, total[key] - parts.reduce((sum, p) => sum + p[key], 0));
  const counts = { input: left("input"), output: left("output"), cache_read: left("cache_read"), cache_write: left("cache_write") };
  return { ...counts, total: counts.input + counts.output + counts.cache_read + counts.cache_write };
}

export const NO_TOKENS: TokenCounts = { input: 0, output: 0, cache_read: 0, cache_write: 0, total: 0 };
