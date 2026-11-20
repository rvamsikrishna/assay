import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Markdown } from "./Markdown";

describe("Markdown", () => {
  it("renders formatting and code", () => {
    const { container } = render(<Markdown text={"**bold** and `code`\n\n- item"} />);
    expect(container.querySelector("strong")?.textContent).toBe("bold");
    expect(container.querySelector("code")?.textContent).toBe("code");
    expect(container.querySelector("li")?.textContent).toBe("item");
  });

  it("never renders raw HTML or scripts", () => {
    const { container } = render(<Markdown text={'<script>alert(1)</script><b onclick="x()">hi</b>'} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("[onclick]")).toBeNull();
    expect(container.innerHTML).not.toContain("alert(1)");
  });

  it("never loads images", () => {
    const { container } = render(<Markdown text={"![leak](https://evil.example.com/x.png?data=secret)"} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("[image: leak]");
    expect(container.innerHTML).not.toContain("evil.example.com");
  });

  it("draws shields.io badges from their URL without loading them", () => {
    const text =
      "![Critical: must fix](https://img.shields.io/badge/Critical-must_fix-555555?style=flat-square&labelColor=b60205) " +
      "![Error handling](https://img.shields.io/badge/Error_handling-eaeef2?style=flat-square)";
    const { container, getByRole } = render(<Markdown text={text} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.innerHTML).not.toContain("shields.io");
    const severity = getByRole("img", { name: "Critical: must fix" });
    const [label, message] = [...severity.querySelectorAll(".shield-part")] as HTMLElement[];
    expect(label?.textContent).toBe("Critical");
    expect(label?.style.background).toBe("rgb(182, 2, 5)");
    expect(message?.textContent).toBe("must fix");
    const heading = getByRole("img", { name: "Error handling" });
    expect(heading.querySelectorAll(".shield-part")).toHaveLength(1);
    expect(heading.textContent).toBe("Error handling");
  });

  it("drops javascript: links and opens others safely", () => {
    const { container } = render(<Markdown text={"[bad](javascript:alert(1)) [good](https://example.com)"} />);
    const links = [...container.querySelectorAll("a")];
    expect(links.some((a) => (a.getAttribute("href") ?? "").startsWith("javascript"))).toBe(false);
    const good = links.find((a) => a.textContent === "good");
    expect(good?.getAttribute("rel")).toBe("noopener noreferrer nofollow");
    expect(good?.getAttribute("target")).toBe("_blank");
  });
});
