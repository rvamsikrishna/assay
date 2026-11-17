// Syntax highlighting as plain token data (no HTML strings), split into lines so whole-file
// highlighting stays correct across multi-line strings and comments.

import type { Element, Root, RootContent } from "hast";
import { common, createLowlight } from "lowlight";

const lowlight = createLowlight(common);

export interface Token {
  text: string;
  className: string;
}

const BY_EXTENSION: Record<string, string> = {
  py: "python",
  pyi: "python",
  ts: "typescript",
  tsx: "typescript",
  mts: "typescript",
  cts: "typescript",
  js: "javascript",
  jsx: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  go: "go",
  rs: "rust",
  java: "java",
  kt: "kotlin",
  kts: "kotlin",
  rb: "ruby",
  php: "php",
  cs: "csharp",
  c: "c",
  h: "c",
  cc: "cpp",
  cpp: "cpp",
  hpp: "cpp",
  swift: "swift",
  m: "objectivec",
  sql: "sql",
  sh: "bash",
  bash: "bash",
  zsh: "bash",
  yaml: "yaml",
  yml: "yaml",
  json: "json",
  toml: "ini",
  ini: "ini",
  md: "markdown",
  css: "css",
  scss: "scss",
  less: "less",
  html: "xml",
  xml: "xml",
  vue: "xml",
  svelte: "xml",
  graphql: "graphql",
  lua: "lua",
  r: "r",
  pl: "perl",
};

export function languageForPath(path: string): string | null {
  const name = path.split("/").pop()?.toLowerCase() ?? "";
  if (name === "makefile") return "makefile";
  const dot = name.lastIndexOf(".");
  if (dot < 0) return null;
  const language = BY_EXTENSION[name.slice(dot + 1)];
  return language !== undefined && lowlight.registered(language) ? language : null;
}

function classOf(node: Element): string {
  const { className } = node.properties;
  return Array.isArray(className) ? className.map(String).join(" ") : "";
}

function walk(nodes: readonly RootContent[], className: string, lines: Token[][]): void {
  for (const node of nodes) {
    if (node.type === "text") {
      const parts = node.value.split("\n");
      parts.forEach((part, index) => {
        if (index > 0) lines.push([]);
        if (part) lines[lines.length - 1]?.push({ text: part, className });
      });
    } else if (node.type === "element") {
      const own = classOf(node);
      walk(node.children, [className, own].filter(Boolean).join(" "), lines);
    }
  }
}

/** Token lines for `lines`; plain text when the language is unknown or highlighting fails. */
export function highlightLines(lines: readonly string[], language: string | null): Token[][] {
  const plain = (): Token[][] => lines.map((text) => (text ? [{ text, className: "" }] : []));
  if (language === null) return plain();
  let tree: Root;
  try {
    tree = lowlight.highlight(language, lines.join("\n"));
  } catch {
    return plain();
  }
  const out: Token[][] = [[]];
  walk(tree.children, "", out);
  while (out.length < lines.length) out.push([]);
  return out.slice(0, lines.length);
}
