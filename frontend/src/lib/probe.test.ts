import { describe, expect, it } from "vitest";

import type { ProbeFunction, ProbeResult } from "../types";
import {
  callText,
  expectText,
  groupFunctions,
  jsonText,
  outcomeText,
  parseAny,
  parseList,
  parseObject,
  probeableFile,
  stubForReachOut,
  stubText,
  valueText,
  whereText,
} from "./probe";

describe("probe helpers", () => {
  it("knows which files a built-in adapter reads", () => {
    expect(probeableFile("app/metrics.py")).toBe(true);
    expect(probeableFile("web/Thing.TSX")).toBe(true);
    expect(probeableFile("README.md")).toBe(false);
  });

  it("reads what you type as JSON", () => {
    expect(parseList("")).toEqual({ ok: true, value: [] });
    expect(parseList("[1, [2]]")).toEqual({ ok: true, value: [1, [2]] });
    expect(parseList("{}")).toEqual({ ok: false, error: "Arguments must be a JSON list, like [1, 2]." });
    const broken = parseList("[1,");
    expect(broken.ok).toBe(false);
    expect(!broken.ok && broken.error.startsWith("Not valid JSON:")).toBe(true);
    expect(parseObject("")).toEqual({ ok: true, value: {} });
    expect(parseObject('{"a": 1}')).toEqual({ ok: true, value: { a: 1 } });
    expect(parseObject("[]").ok).toBe(false);
    expect(parseObject("null").ok).toBe(false);
    expect(parseObject("[1,").ok).toBe(false);
    expect(parseAny("  ")).toEqual({ ok: true, value: null });
    expect(parseAny("3")).toEqual({ ok: true, value: 3 });
    expect(jsonText([1, { a: null }])).toBe('[1,{"a":null}]');
    expect(jsonText(undefined)).toBe("");
  });

  it("writes calls the way you would", () => {
    expect(valueText({ $expr: "date(2024, 1, 1)" })).toBe("date(2024, 1, 1)");
    expect(valueText({ a: [1, { $expr: "x" }] })).toBe('{"a": [1, x]}');
    expect(valueText(undefined)).toBe("undefined");
    expect(callText("metric_0_1", [[]], {}, "python")).toBe("metric_0_1([])");
    expect(callText("alert", [42], { amount: 10 }, "python")).toBe("alert(42, amount=10)");
    expect(callText("alert", [42], { amount: 10 }, "typescript")).toBe('alert(42, {"amount": 10})');
    expect(callText("Orders.total", [[1]], {}, "python", { $expr: "Orders(2)" })).toBe("Orders(2).total([1])");
    expect(callText("Orders.total", [], {}, "python")).toBe("Orders.total()");
    expect(callText("f", ["x".repeat(400)], {}, "python").endsWith("…")).toBe(true);
  });

  it("says what you expect", () => {
    expect(expectText({ kind: "any", calls: [] })).toBe("");
    expect(expectText({ kind: "returns", value: 3, calls: [] })).toBe("returns 3");
    expect(expectText({ kind: "raises", type: "KeyError", calls: [{ stub: "db.save", times: 1 }] })).toBe(
      "raises KeyError; db.save called once",
    );
    expect(expectText({ kind: "raises", calls: [{ stub: "send", times: 0 }] })).toBe("raises an error; send called 0 times");
  });

  it("says what happened", () => {
    const base: ProbeResult = {
      protocol: 1,
      status: "returned",
      phase: "call",
      value: { repr: "3.0", type: "float", has_json: true, json: 3 },
      exception: null,
      stdout: "",
      stderr: "",
      duration_ms: 4,
      calls: [],
      blocked: [],
      trace: null,
      has_trace: false,
    };
    expect(outcomeText(base)).toBe("Returned 3.0");
    const error = { type: "ZeroDivisionError", message: "division by zero", traceback: "", where: null };
    expect(outcomeText({ ...base, status: "raised", exception: error })).toBe("Raised ZeroDivisionError: division by zero");
    expect(outcomeText({ ...base, status: "timeout" })).toBe("Did not finish in time");
    expect(outcomeText({ ...base, status: "crashed", phase: "load", exception: { ...error, message: "" } })).toBe(
      "Failed before the call: ZeroDivisionError",
    );
    expect(outcomeText({ ...base, status: "crashed", exception: null })).toBe("Crashed: an error");
    expect(whereText({ path: "a.py", line: 5 })).toBe("a.py:5");
    expect(whereText(null)).toBe("");
  });

  it("describes stubs", () => {
    expect(stubText({ target: "firebase_admin", behaviour: "fake", value: null })).toBe("firebase_admin: fake, records calls");
    expect(stubText({ target: "db.get", behaviour: "return", value: { id: 1 } })).toBe('db.get: returns {"id": 1}');
    expect(stubText({ target: "send", behaviour: "raise", value: { type: "TimeoutError", message: "slow" } })).toBe(
      "send: raises TimeoutError (slow)",
    );
    expect(stubText({ target: "send", behaviour: "raise", value: null })).toBe("send: raises Exception");
  });

  it("starts a stub from a blocked reach-out", () => {
    const where = { path: "src/app/notify.py", line: 4 };
    expect(stubForReachOut({ where, function: "send" }, "python")).toEqual({
      target: "app.notify.send",
      behaviour: "fake",
      value: null,
    });
    expect(stubForReachOut({ where: { path: "app/__init__.py", line: 1 }, function: "boot" }, "python")?.target).toBe("app.boot");
    expect(stubForReachOut({ where: { path: "src/n.ts", line: 2 }, function: "Notifier.send" }, "typescript")?.target).toBe(
      "src/n.ts#send",
    );
    expect(stubForReachOut({ where: null, function: "send" }, "python")).toBeNull();
    expect(stubForReachOut({ where, function: "<module>" }, "python")).toBeNull();
  });

  it("groups functions by file, changed first", () => {
    const fn = (path: string, qualname: string, line: number, changed: boolean): ProbeFunction => ({
      path,
      qualname,
      name: qualname,
      line,
      end_line: line + 2,
      signature: "",
      language: "python",
      doc: "",
      blocked: "",
      changed,
      callers: [],
    });
    const functions = [fn("a.py", "old", 1, false), fn("a.py", "late", 9, true), fn("a.py", "early", 4, true), fn("b.py", "x", 1, false)];
    expect(groupFunctions(functions, false)).toEqual([["a.py", [functions[2], functions[1]]]]);
    const all = groupFunctions(functions, true);
    expect(all.map(([path, list]) => [path, list.map((f) => f.qualname)])).toEqual([
      ["a.py", ["early", "late", "old"]],
      ["b.py", ["x"]],
    ]);
  });
});
