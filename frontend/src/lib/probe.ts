// Pure helpers for the Probe tab: reading what you type, and saying what happened in words.

import type { ProbeBehaviour, ProbeExpect, ProbeFunction, ProbeResult, ProbeStub, ProbeWhere } from "../types";

/** Files a built-in adapter can read. A plugin's languages still show in the Probe tab. */
const PROBE_EXTENSIONS = [".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".mjs", ".cjs", ".jsx"];

export function probeableFile(path: string): boolean {
  const lower = path.toLowerCase();
  return PROBE_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

export type Parsed<T> = { ok: true; value: T } | { ok: false; error: string };

/** JSON text as a list, an object or any value; empty text is the empty default. */
export function parseList(text: string): Parsed<unknown[]> {
  const parsed = parseAny(text, []);
  if (!parsed.ok) return parsed;
  return Array.isArray(parsed.value) ? { ok: true, value: parsed.value } : { ok: false, error: "Arguments must be a JSON list, like [1, 2]." };
}

export function parseObject(text: string): Parsed<Record<string, unknown>> {
  const parsed = parseAny(text, {});
  if (!parsed.ok) return parsed;
  const value = parsed.value;
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return { ok: false, error: 'Named arguments must be a JSON object, like {"limit": 5}.' };
  }
  return { ok: true, value: value as Record<string, unknown> };
}

export function parseAny(text: string, empty: unknown = null): Parsed<unknown> {
  if (!text.trim()) return { ok: true, value: empty };
  try {
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch (err: unknown) {
    const detail = err instanceof Error ? err.message : String(err);
    return { ok: false, error: `Not valid JSON: ${detail}` };
  }
}

/** A value as the JSON text it is edited as. */
export function jsonText(value: unknown): string {
  return value === undefined ? "" : JSON.stringify(value);
}

function isExpr(value: unknown): value is { $expr: string } {
  return (
    value !== null &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.keys(value).length === 1 &&
    typeof (value as { $expr?: unknown }).$expr === "string"
  );
}

/** A value as it reads in a call: expressions as written, everything else as JSON. */
export function valueText(value: unknown): string {
  if (isExpr(value)) return value.$expr;
  if (Array.isArray(value)) return `[${value.map(valueText).join(", ")}]`;
  if (value !== null && typeof value === "object") {
    return `{${Object.entries(value).map(([k, v]) => `${JSON.stringify(k)}: ${valueText(v)}`).join(", ")}}`;
  }
  return value === undefined ? "undefined" : JSON.stringify(value);
}

/** "metric_0_1([])", "alert(42, amount=10)" in Python, or with an options object in TypeScript. */
export function callText(
  qualname: string,
  args: unknown[],
  kwargs: Record<string, unknown>,
  language: string,
  receiver: { $expr: string } | null = null,
): string {
  const parts = args.map(valueText);
  const named = Object.entries(kwargs);
  if (named.length > 0) {
    if (language === "python") parts.push(...named.map(([k, v]) => `${k}=${valueText(v)}`));
    else parts.push(valueText(kwargs));
  }
  const dot = qualname.lastIndexOf(".");
  const callee = dot > 0 && receiver ? `${receiver.$expr}.${qualname.slice(dot + 1)}` : qualname;
  const text = `${callee}(${parts.join(", ")})`;
  return text.length > 300 ? `${text.slice(0, 300)}…` : text;
}

function times(count: number): string {
  return count === 1 ? "once" : `${count} times`;
}

/** What you expect, in words; empty when nothing is expected. */
export function expectText(expect: ProbeExpect): string {
  const parts: string[] = [];
  if (expect.kind === "returns") parts.push(`returns ${valueText(expect.value)}`);
  if (expect.kind === "raises") parts.push(`raises ${expect.type ?? "an error"}`);
  for (const call of expect.calls) parts.push(`${call.stub} called ${times(call.times)}`);
  return parts.join("; ");
}

export function whereText(where: ProbeWhere | null | undefined): string {
  return where ? `${where.path}:${where.line}` : "";
}

/** One line: what the call did. */
export function outcomeText(result: ProbeResult): string {
  const error = result.exception;
  const errorWords = error ? `${error.type}${error.message ? `: ${error.message}` : ""}` : "an error";
  switch (result.status) {
    case "returned":
      return `Returned ${result.value?.repr ?? ""}`;
    case "raised":
      return `Raised ${errorWords}`;
    case "timeout":
      return "Did not finish in time";
    default:
      return result.phase === "call" ? `Crashed: ${errorWords}` : `Failed before the call: ${errorWords}`;
  }
}

const BEHAVIOUR_WORDS: Record<ProbeBehaviour, string> = {
  fake: "fake, records calls",
  return: "returns",
  raise: "raises",
};

export function stubText(stub: ProbeStub): string {
  if (stub.behaviour === "fake") return `${stub.target}: ${BEHAVIOUR_WORDS.fake}`;
  if (stub.behaviour === "raise") {
    const error = stub.value as { type?: string; message?: string } | null;
    return `${stub.target}: raises ${error?.type ?? "Exception"}${error?.message ? ` (${error.message})` : ""}`;
  }
  return `${stub.target}: returns ${valueText(stub.value)}`;
}

/**
 * A stub to start from for a blocked reach-out: the function in the repository that tried. You
 * may need to move it to where the probed code looks the name up.
 */
export function stubForReachOut(
  blocked: { where: ProbeWhere | null; function: string },
  language: string,
): ProbeStub | null {
  if (!blocked.where || !blocked.function || blocked.function === "<module>") return null;
  if (language === "python") {
    let module = blocked.where.path.replace(/\.py$/, "").replace(/\/__init__$/, "");
    if (module.startsWith("src/")) module = module.slice(4);
    return { target: `${module.split("/").join(".")}.${blocked.function}`, behaviour: "fake", value: null };
  }
  const name = blocked.function.split(".").pop() ?? blocked.function;
  return { target: `${blocked.where.path}#${name}`, behaviour: "fake", value: null };
}

/** Functions by file, changed ones first, then in file order. */
export function groupFunctions(functions: ProbeFunction[], showAll: boolean): [string, ProbeFunction[]][] {
  const shown = showAll ? functions : functions.filter((f) => f.changed);
  const groups = new Map<string, ProbeFunction[]>();
  for (const fn of shown) {
    const list = groups.get(fn.path) ?? [];
    list.push(fn);
    groups.set(fn.path, list);
  }
  for (const list of groups.values()) {
    list.sort((a, b) => Number(b.changed) - Number(a.changed) || a.line - b.line);
  }
  return [...groups.entries()];
}

export function functionKey(path: string, qualname: string): string {
  return `${path}::${qualname}`;
}

/** A new empty expectation. */
export function anyExpect(): ProbeExpect {
  return { kind: "any", calls: [] };
}
