// shields.io badge links, read without loading them. Comments posted from findings start with
// badges (assay.github.posting); the preview draws them from the URL so it matches GitHub.

export interface Shield {
  label: string | null;
  message: string;
  /** Hex colours, without "#". */
  colour: string;
  labelColour: string;
}

const PREFIX = "https://img.shields.io/badge/";
const HEX = /^[0-9a-f]{6}$/i;
const DEFAULT_LABEL_COLOUR = "555555";

function text(part: string): string {
  // Doubled dashes and underscores are literal; a single underscore is a space.
  const literal: Record<string, string> = { __: "_", _: " ", "--": "-" };
  return decodeURIComponent(part).replace(/__|_|--/g, (token) => literal[token] ?? token);
}

/** The badge a static shields.io URL shows, or null for anything else (only hex colours). */
export function parseShield(src: string | undefined): Shield | null {
  if (!src?.startsWith(PREFIX)) return null;
  const [path = "", query = ""] = src.slice(PREFIX.length).split("?", 2);
  // Split on single dashes only; "--" is an escaped dash inside a part.
  const parts = path.split(/(?<!-)-(?!-)/);
  if (parts.length < 2 || parts.length > 3) return null;
  const colour = parts.pop() ?? "";
  const labelColour = new URLSearchParams(query).get("labelColor") ?? DEFAULT_LABEL_COLOUR;
  if (!HEX.test(colour) || !HEX.test(labelColour)) return null;
  try {
    const [first = "", second] = parts.map(text);
    return second === undefined
      ? { label: null, message: first, colour, labelColour }
      : { label: first, message: second, colour, labelColour };
  } catch {
    return null; // malformed percent-encoding
  }
}

/** Black or white text, whichever reads better on the colour. */
export function textOn(hex: string): string {
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const luminance = (0.299 * (r ?? 0) + 0.587 * (g ?? 0) + 0.114 * (b ?? 0)) / 255;
  return luminance > 0.6 ? "#1f2328" : "#ffffff";
}
