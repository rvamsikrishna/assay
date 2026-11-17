import { describe, expect, it } from "vitest";

import { highlightLines, languageForPath } from "./highlight";

function text(line: { text: string }[] | undefined): string {
  return (line ?? []).map((t) => t.text).join("");
}

describe("languageForPath", () => {
  it("maps extensions to registered grammars", () => {
    expect(languageForPath("src/app.py")).toBe("python");
    expect(languageForPath("web/App.TSX")).toBe("typescript");
    expect(languageForPath("Makefile")).toBe("makefile");
    expect(languageForPath("README")).toBeNull();
    expect(languageForPath("data.unknownext")).toBeNull();
  });
});

describe("highlightLines", () => {
  it("keeps every line's text exactly", () => {
    const lines = ['def f(x):', '    """doc', '    string"""', "    return x  # done", ""];
    const tokens = highlightLines(lines, "python");
    expect(tokens).toHaveLength(lines.length);
    expect(tokens.map(text)).toEqual(lines);
  });

  it("carries a multi-line string's class onto the following line", () => {
    const tokens = highlightLines(['x = """start', 'middle"""'], "python");
    const second = tokens[1] ?? [];
    expect(second.some((t) => t.className.includes("hljs-string"))).toBe(true);
  });

  it("falls back to plain text", () => {
    expect(highlightLines(["a", "", "b"], null)).toEqual([[{ text: "a", className: "" }], [], [{ text: "b", className: "" }]]);
    expect(highlightLines(["a"], "not-a-language")).toEqual([[{ text: "a", className: "" }]]);
  });
});
