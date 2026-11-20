// Replaying a recorded probe run: step by step through the code, and over the flow diagram.

import type { DiagramNode, TraceStep } from "../types";

export interface StackEntry {
  function: string;
  path: string;
  line: number;
}

/** The state after one step: where the run is, who called it, and the current function's values. */
export interface Frame {
  index: number;
  step: TraceStep;
  stack: StackEntry[];
  /** Every variable of the current function known so far, by name. */
  locals: Record<string, string>;
}

interface Open extends StackEntry {
  values: Record<string, string>;
}

/** One frame per step. A return's frame still shows the function it returns from. */
export function buildFrames(steps: TraceStep[]): Frame[] {
  const stack: Open[] = [];
  const frames: Frame[] = [];
  steps.forEach((step, index) => {
    if (step.kind === "call") {
      stack.push({ function: step.function, path: step.path, line: step.line, values: { ...step.values } });
    } else if (stack.length === 0) {
      // A trace that starts inside a function: open it from what this step knows.
      stack.push({ function: step.function, path: step.path, line: step.line, values: {} });
    }
    const top = stack[stack.length - 1];
    if (top) {
      top.line = step.line;
      top.path = step.path;
      if (step.kind === "line") top.values = { ...top.values, ...step.values };
    }
    frames.push({
      index,
      step,
      stack: stack.map(({ function: fn, path, line }) => ({ function: fn, path, line })),
      locals: { ...(top?.values ?? {}) },
    });
    if (step.kind === "return") stack.pop();
  });
  return frames;
}

function valuesText(values: Record<string, string>): string {
  return Object.entries(values)
    .map(([name, value]) => `${name}=${value}`)
    .join(", ");
}

/** One line for the step list. */
export function stepText(step: TraceStep): string {
  switch (step.kind) {
    case "call":
      return `${step.function}(${valuesText(step.values)})`;
    case "return":
      return `${step.function} returned ${step.value ?? ""}`;
    case "exception":
      return `${step.function}: ${step.value ?? "error"}`;
    default: {
      const changed = valuesText(step.values);
      return changed ? `line ${step.line}: ${changed}` : `line ${step.line}`;
    }
  }
}

/** The index of the next (or previous) step in another function or on another line. */
export function nextCall(steps: TraceStep[], from: number, direction: 1 | -1): number {
  for (let i = from + direction; i >= 0 && i < steps.length; i += direction) {
    if (steps[i]?.kind === "call" || steps[i]?.kind === "return") return i;
  }
  return direction > 0 ? steps.length - 1 : 0;
}

// The diagram.

/** The node whose anchor holds the step's line; the tightest one when anchors overlap. */
export function nodeForStep(step: { path: string; line: number }, nodes: DiagramNode[]): string | null {
  let best: { id: string; span: number } | null = null;
  for (const node of nodes) {
    for (const anchor of node.anchors) {
      if (anchor.path !== step.path || step.line < anchor.start_line || step.line > anchor.end_line) continue;
      const span = anchor.end_line - anchor.start_line;
      if (best === null || span < best.span) best = { id: node.id, span };
    }
  }
  return best?.id ?? null;
}

export interface DiagramReplay {
  /** The node the run is in at this step: the step's own, else the nearest caller's that has one. */
  current: string | null;
  /** The step itself is in code no node covers. */
  outside: boolean;
  /** Nodes reached so far, with the order each was first reached (1, 2, ...). */
  reached: Map<string, number>;
  /** Labels for edges the run went along: "from>to" to the arguments, and what came back. */
  edges: Map<string, string>;
  /** Functions reached that no node covers, in the order reached. */
  others: StackEntry[];
}

export function edgeKey(from: string, to: string): string {
  return `${from}>${to}`;
}

function short(text: string, limit = 40): string {
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

/** What the run had done by step `upto`, in the diagram's terms. */
export function diagramReplay(steps: TraceStep[], nodes: DiagramNode[], upto: number): DiagramReplay {
  const reached = new Map<string, number>();
  const edges = new Map<string, string>();
  const others: StackEntry[] = [];
  const seenOthers = new Set<string>();
  // The node of each open call; null for code outside every node.
  const open: (string | null)[] = [];
  // Which edge each open call came in by, to add its return value.
  const via: (string | null)[] = [];
  let current: string | null = null;
  let outside = false;
  const last = Math.min(upto, steps.length - 1);
  for (let i = 0; i <= last; i++) {
    const step = steps[i];
    if (!step) continue;
    const node = nodeForStep(step, nodes);
    if (node !== null && !reached.has(node)) reached.set(node, reached.size + 1);
    if (step.kind === "call") {
      const caller = [...open].reverse().find((n) => n !== null) ?? null;
      let key: string | null = null;
      if (node !== null && caller !== null && caller !== node) {
        key = edgeKey(caller, node);
        edges.set(key, short(valuesText(step.values)) || "called");
      }
      if (node === null) {
        const id = `${step.function}@${step.path}`;
        if (!seenOthers.has(id)) {
          seenOthers.add(id);
          others.push({ function: step.function, path: step.path, line: step.line });
        }
      }
      open.push(node);
      via.push(key);
    } else if (step.kind === "return") {
      const key = via.pop() ?? null;
      open.pop();
      if (key !== null) edges.set(key, `${edges.get(key) ?? ""} → ${short(step.value ?? "")}`);
    }
    current = node ?? [...open].reverse().find((n) => n !== null) ?? null;
    outside = node === null;
  }
  return { current, outside, reached, edges, others };
}

/**
 * Outside services the run stubbed, by node: a data store or external service whose name
 * mentions a stub's package or name. A guess, so it only labels nodes.
 */
export function stubbedNodes(nodes: DiagramNode[], calls: { stub: string; call: string }[]): Map<string, string[]> {
  const found = new Map<string, string[]>();
  for (const node of nodes) {
    if (node.kind !== "external_service" && node.kind !== "data_store") continue;
    const words = `${node.label} ${node.description}`.toLowerCase();
    const hits = calls.filter((call) => {
      const name = call.stub.split(/[.#/]/).find(Boolean)?.replace(/[_-]admin$/, "") ?? "";
      return name.length >= 2 && words.includes(name.toLowerCase());
    });
    if (hits.length > 0) found.set(node.id, hits.map((h) => h.call));
  }
  return found;
}
