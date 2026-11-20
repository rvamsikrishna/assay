import { describe, expect, it } from "vitest";

import { parseShield, textOn } from "./shields";

describe("parseShield", () => {
  it("reads label, message and colours", () => {
    expect(
      parseShield("https://img.shields.io/badge/High-fix_before_merging-555555?style=flat-square&labelColor=d93f0b"),
    ).toEqual({ label: "High", message: "fix before merging", colour: "555555", labelColour: "d93f0b" });
  });

  it("reads a message-only badge and escaped dashes and underscores", () => {
    expect(parseShield("https://img.shields.io/badge/snake__case--name-eaeef2")).toEqual({
      label: null,
      message: "snake_case-name",
      colour: "eaeef2",
      labelColour: "555555",
    });
  });

  it("refuses anything that is not a plain static badge", () => {
    expect(parseShield(undefined)).toBeNull();
    expect(parseShield("https://evil.example.com/badge/a-b-555555")).toBeNull();
    expect(parseShield("https://img.shields.io/badge/a-red")).toBeNull();
    expect(parseShield("https://img.shields.io/badge/a-b-555555?labelColor=red;x")).toBeNull();
    expect(parseShield("https://img.shields.io/badge/a-b-c-d-555555")).toBeNull();
    expect(parseShield("https://img.shields.io/badge/%E0%A4%A-555555")).toBeNull();
  });
});

describe("textOn", () => {
  it("picks dark text on light colours and white on dark ones", () => {
    expect(textOn("eaeef2")).toBe("#1f2328");
    expect(textOn("b60205")).toBe("#ffffff");
  });
});
