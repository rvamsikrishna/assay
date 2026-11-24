import { describe, expect, it } from "vitest";

import { splitPaste } from "./paste";

const A = "https://github.com/acme/payments-api/pull/1283";
const B = "https://github.com/acme/merchant-dashboard/pull/4547";

describe("splitPaste", () => {
  it("takes links alone", () => {
    expect(splitPaste(`${A}\n${B}`)).toEqual({ links: [A, B], note: "" });
  });

  it("keeps the rest as the note", () => {
    const text = `${A}\n${B}\nHey, focus on the refund flow.\nAlso check the webhook retries.`;
    expect(splitPaste(text)).toEqual({
      links: [A, B],
      note: "Hey, focus on the refund flow.\nAlso check the webhook retries.",
    });
  });

  it("takes links from inside sentences and tidies what is left", () => {
    const text = `Review ${A} and ${B}, focusing on idempotency.`;
    expect(splitPaste(text)).toEqual({
      links: [A, B],
      note: "Review and, focusing on idempotency.",
    });
  });

  it("drops lines that held only links and list markers", () => {
    const text = `- ${A}\n- ${B}\n\n\n\nLook at the migration.`;
    expect(splitPaste(text)).toEqual({
      links: [A, B],
      note: "Look at the migration.",
    });
  });

  it("reads tabs, queries, the short form and repeats", () => {
    const files = `${A}/files?w=1#diff-1`;
    const text = `${files} acme/web#4 github.com/acme/api/pull/7 acme/web#4 ${files}`;
    expect(splitPaste(text).links).toEqual([files, "acme/web#4", "github.com/acme/api/pull/7"]);
    expect(splitPaste(text).note).toBe("");
  });

  it("does not take issue links or paths", () => {
    const text = "See https://github.com/acme/web/issues/4 and src/a#b";
    expect(splitPaste(text)).toEqual({ links: [], note: text });
  });
});
