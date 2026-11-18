import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api } from "../api";
import { ExportButtons } from "./ExportButtons";

const exported = { filename: "acme-shop-1-review.md", text: "# Sortable orders\n" };

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ExportButtons", () => {
  it("copies the Markdown", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "exportMarkdown").mockResolvedValue(exported);
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    render(<ExportButtons prId={1} />);
    await user.click(screen.getByRole("button", { name: "Copy as Markdown" }));
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
    expect(write).toHaveBeenCalledWith("# Sortable orders\n");
  });

  it("saves a file with the suggested name", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "exportMarkdown").mockResolvedValue(exported);
    const create = vi.fn(() => "blob:x");
    const revoke = vi.fn();
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke });
    let saved = "";
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      saved = this.download;
    });
    render(<ExportButtons prId={1} />);
    await user.click(screen.getByRole("button", { name: "Download .md" }));
    expect(await screen.findByText("Saved acme-shop-1-review.md.")).toBeInTheDocument();
    expect(click).toHaveBeenCalledOnce();
    expect(saved).toBe("acme-shop-1-review.md");
    expect(revoke).toHaveBeenCalledWith("blob:x");
    expect(document.querySelector("a[download]")).toBeNull();
  });

  it("shows why the export failed", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "exportMarkdown").mockRejectedValue(new ApiError(404, "pull request not found"));
    render(<ExportButtons prId={1} />);
    await user.click(screen.getByRole("button", { name: "Copy as Markdown" }));
    expect(await screen.findByText("pull request not found")).toHaveClass("error");
    expect(screen.getByRole("button", { name: "Copy as Markdown" })).toBeEnabled();
  });
});
