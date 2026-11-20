// Your tags on PRs: the same normalising as the server (assay.tags), and a colour per tag.

export const MAX_TAGS = 10;
export const MAX_TAG_LENGTH = 40;

/** Trimmed, lower case, single spaces; "" for nothing. */
export function normaliseTag(raw: string): string {
  return raw.replace(/\s+/g, " ").trim().toLowerCase();
}

// Ten hues far enough apart to tell at a glance: blue, green, orange, purple, pink, teal,
// amber, indigo, red, lime.
const HUES = [212, 145, 24, 275, 330, 185, 42, 248, 0, 95] as const;

/** A hue from the name (FNV-1a), so a tag keeps its colour everywhere. */
export function tagHue(tag: string): number {
  let hash = 0x811c9dc5;
  for (const ch of tag) {
    hash ^= ch.codePointAt(0) ?? 0;
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return HUES[hash % HUES.length] ?? 0;
}

/** Every tag across the PRs, alphabetical. */
export function allTags(lists: readonly (readonly string[])[]): string[] {
  return [...new Set(lists.flat())].sort((a, b) => a.localeCompare(b));
}
