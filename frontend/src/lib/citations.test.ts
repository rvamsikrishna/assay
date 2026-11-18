import { describe, expect, it } from "vitest";

import { parseCitation } from "./citations";

describe("parseCitation", () => {
  it("reads single lines, ranges and the base version", () => {
    expect(parseCitation("api.py:6")).toEqual({ path: "api.py", start: 6, end: 6, side: "RIGHT" });
    expect(parseCitation("src/app/db.py:4-5")).toEqual({ path: "src/app/db.py", start: 4, end: 5, side: "RIGHT" });
    expect(parseCitation(" migrations/0002.sql:1 (base) ")).toEqual({
      path: "migrations/0002.sql",
      start: 1,
      end: 1,
      side: "LEFT",
    });
  });

  it("ignores ordinary inline code", () => {
    for (const text of ["sort", "request.args['sort']", "a:b", "x.py:0", "x.py:9-3", "http://h:80", "a b.py:3"]) {
      expect(parseCitation(text)).toBeNull();
    }
  });
});
