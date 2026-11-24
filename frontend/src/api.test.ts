import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, eventsUrl, readToken, setToken } from "./api";

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn<typeof fetch>(() =>
    Promise.resolve(
      new Response(typeof body === "string" ? body : JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      }),
    ),
  );
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("token handling", () => {
  it("reads the token from the meta tag", () => {
    const doc = document.implementation.createHTMLDocument("t");
    const meta = doc.createElement("meta");
    meta.name = "assay-token";
    meta.content = "abc";
    doc.head.append(meta);
    expect(readToken(doc)).toBe("abc");
    expect(readToken(document.implementation.createHTMLDocument("none"))).toBe("");
  });

  it("sends the token on every request and JSON bodies with a content type", async () => {
    setToken("secret-token");
    const fetchMock = mockFetch(200, { added: [], errors: [] });
    await api.addPrs(["https://github.com/o/r/pull/1"]);
    const [url, init = {}] = fetchMock.mock.calls[0] ?? [""];
    expect(url).toBe("/api/prs");
    expect(init.method).toBe("POST");
    expect(init.headers).toEqual({
      "x-assay-token": "secret-token",
      "content-type": "application/json",
    });
    expect(init.body).toBe(
      JSON.stringify({
        urls: ["https://github.com/o/r/pull/1"],
        note: "",
        feature: false,
        feature_name: "",
        kind: "feature",
      }),
    );
  });

  it("puts the token in the events URL, escaped", () => {
    setToken("a b&c");
    expect(eventsUrl(3)).toBe("/api/events?token=a%20b%26c&since=3");
  });

  it("encodes file paths", async () => {
    const fetchMock = mockFetch(200, {});
    await api.getFile(1, "dir with space/a&b.py", "LEFT");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/prs/1/file?path=dir%20with%20space%2Fa%26b.py&side=LEFT");
  });
});

describe("errors", () => {
  it("surfaces posting problems", async () => {
    mockFetch(409, { detail: { problems: ["The PR has new commits.", "Pending review."] } });
    const error = await api.postReview(1, "COMMENT", "", "0".repeat(64), false).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(409);
    expect((error as ApiError).problems).toEqual(["The PR has new commits.", "Pending review."]);
  });

  it("uses string details as the message", async () => {
    mockFetch(404, { detail: "pull request not found" });
    await expect(api.getPr(9)).rejects.toThrow("pull request not found");
  });

  it("summarises validation errors", async () => {
    mockFetch(422, { detail: [{ loc: ["body"], msg: "x" }] });
    await expect(api.addPrs([])).rejects.toThrow("The request was not valid.");
  });

  it("falls back to the status when the body is not JSON", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("oops", { status: 502, statusText: "Bad Gateway" }))));
    await expect(api.listPrs()).rejects.toThrow("502 Bad Gateway");
  });
});

describe("Markdown export", () => {
  it("returns the text and the file name the server suggests", async () => {
    setToken("t");
    const fn = vi.fn<typeof fetch>(() =>
      Promise.resolve(
        new Response("# Title\n", {
          status: 200,
          headers: { "content-disposition": 'attachment; filename="acme-shop-1-review.md"' },
        }),
      ),
    );
    vi.stubGlobal("fetch", fn);
    expect(await api.exportMarkdown(1)).toEqual({ filename: "acme-shop-1-review.md", text: "# Title\n" });
    expect(fn.mock.calls[0]?.[0]).toBe("/api/prs/1/export.md");
    expect(fn.mock.calls[0]?.[1]).toEqual({ headers: { "x-assay-token": "t" } });
  });

  it("falls back to a plain name and raises API errors", async () => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(() => Promise.resolve(new Response("x", { status: 200 }))));
    expect((await api.exportMarkdown(2)).filename).toBe("review.md");
    mockFetch(404, { detail: "pull request not found" });
    await expect(api.exportMarkdown(3)).rejects.toThrow("pull request not found");
  });
});
