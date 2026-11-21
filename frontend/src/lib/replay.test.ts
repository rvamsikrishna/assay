import { describe, expect, it } from "vitest";

import type { DiagramNode, TraceStep } from "../types";
import { buildFrames, diagramReplay, edgeKey, nextCall, nodeForStep, stepText, stubbedNodes } from "./replay";

const step = (kind: TraceStep["kind"], fn: string, line: number, values: Record<string, string> = {}, value?: string, path = "app/m.py"): TraceStep => ({
  kind,
  path,
  line,
  function: fn,
  depth: 0,
  values,
  ...(value !== undefined ? { value } : {}),
});

// total(rows) calls helper(r) once, then divides.
const STEPS: TraceStep[] = [
  step("call", "total", 10, { rows: "[]" }),
  step("line", "total", 11),
  step("line", "total", 12, { t: "0" }),
  step("call", "helper", 3, { r: "1" }),
  step("line", "helper", 4),
  step("return", "helper", 4, {}, "2"),
  step("line", "total", 13, { t: "2" }),
  step("exception", "total", 13, {}, "ZeroDivisionError: division by zero"),
  step("return", "total", 13, {}, "None"),
];

const node = (id: string, kind: DiagramNode["kind"], start: number, end: number, label = id, path = "app/m.py"): DiagramNode => ({
  id,
  kind,
  label,
  status: "modified",
  description: "",
  anchors: start ? [{ path, start_line: start, end_line: end }] : [],
  findings: [],
});

describe("replay", () => {
  it("builds frames with the call stack and the current function's values", () => {
    const frames = buildFrames(STEPS);
    expect(frames).toHaveLength(9);
    expect(frames[2]?.locals).toEqual({ rows: "[]", t: "0" });
    expect(frames[3]?.stack.map((s) => s.function)).toEqual(["total", "helper"]);
    expect(frames[3]?.locals).toEqual({ r: "1" });
    // The return still shows helper; the next step is back in total with its values.
    expect(frames[5]?.stack.map((s) => s.function)).toEqual(["total", "helper"]);
    expect(frames[6]?.stack).toEqual([{ function: "total", path: "app/m.py", line: 13 }]);
    expect(frames[6]?.locals).toEqual({ rows: "[]", t: "2" });
  });

  it("opens a function for a trace that starts inside one", () => {
    const frames = buildFrames([step("line", "inner", 7, { a: "1" })]);
    expect(frames[0]?.stack).toEqual([{ function: "inner", path: "app/m.py", line: 7 }]);
    expect(frames[0]?.locals).toEqual({ a: "1" });
  });

  it("words each step", () => {
    expect(STEPS.map(stepText)).toEqual([
      "total(rows=[])",
      "line 11",
      "line 12: t=0",
      "helper(r=1)",
      "line 4",
      "helper returned 2",
      "line 13: t=2",
      "total: ZeroDivisionError: division by zero",
      "total returned None",
    ]);
    expect(stepText(step("exception", "f", 1))).toBe("f: error");
    expect(stepText(step("return", "f", 1))).toBe("f returned ");
  });

  it("jumps between calls and returns", () => {
    expect(nextCall(STEPS, 0, 1)).toBe(3);
    expect(nextCall(STEPS, 3, 1)).toBe(5);
    expect(nextCall(STEPS, 5, -1)).toBe(3);
    expect(nextCall(STEPS, 8, 1)).toBe(8);
    expect(nextCall(STEPS, 0, -1)).toBe(0);
  });

  it("finds the tightest node around a line", () => {
    const nodes = [node("module", "component", 1, 50), node("total", "function", 10, 14), node("other", "function", 10, 14, "o", "b.py")];
    expect(nodeForStep({ path: "app/m.py", line: 11 }, nodes)).toBe("total");
    expect(nodeForStep({ path: "app/m.py", line: 30 }, nodes)).toBe("module");
    expect(nodeForStep({ path: "c.py", line: 1 }, nodes)).toBeNull();
  });

  it("follows the run over the diagram", () => {
    const nodes = [node("total", "entry_point", 10, 14), node("helper", "function", 3, 5), node("db", "data_store", 0, 0)];
    const early = diagramReplay(STEPS, nodes, 2);
    expect(early.current).toBe("total");
    expect(early.outside).toBe(false);
    expect([...early.reached]).toEqual([["total", 1]]);
    const inside = diagramReplay(STEPS, nodes, 4);
    expect(inside.current).toBe("helper");
    expect(inside.edges.get(edgeKey("total", "helper"))).toBe("r=1");
    const done = diagramReplay(STEPS, nodes, 99);
    expect([...done.reached]).toEqual([
      ["total", 1],
      ["helper", 2],
    ]);
    expect(done.edges.get(edgeKey("total", "helper"))).toBe("r=1 → 2");
    expect(done.others).toEqual([]);
  });

  it("lists code no node covers, once", () => {
    const steps = [
      step("call", "total", 10, { rows: "[]" }),
      step("call", "util", 1, {}, undefined, "lib/u.py"),
      step("return", "util", 2, {}, "1", "lib/u.py"),
      step("call", "util", 1, {}, undefined, "lib/u.py"),
      step("return", "util", 2, {}, "1", "lib/u.py"),
    ];
    const replay = diagramReplay(steps, [node("total", "function", 10, 14)], 4);
    expect(replay.others).toEqual([{ function: "util", path: "lib/u.py", line: 1 }]);
    expect(replay.current).toBe("total");
    expect(replay.outside).toBe(true);
    expect(replay.edges.size).toBe(0);
  });

  it("labels stubbed services by name", () => {
    const nodes = [node("fcm", "external_service", 0, 0, "Firebase messaging"), node("db", "data_store", 0, 0, "orders db"), node("f", "function", 1, 2, "db helper")];
    const calls = [
      { stub: "firebase_admin", call: "firebase_admin.messaging.send(x)" },
      { stub: "app.db", call: "app.db.execute('SELECT 1')" },
    ];
    const found = stubbedNodes(nodes, calls);
    expect(found.get("fcm")).toEqual(["firebase_admin.messaging.send(x)"]);
    expect(found.has("db")).toBe(false); // "app" is not in "orders db"
    expect(found.has("f")).toBe(false); // only services and stores
    expect(stubbedNodes(nodes, [{ stub: "db", call: "db.execute()" }]).get("db")).toEqual(["db.execute()"]);
  });
});
