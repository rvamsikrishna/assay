import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { isTyping, useKeys } from "./keys";

function Harness({ onJ }: { onJ: () => void }) {
  useKeys({ j: onJ });
  return (
    <div>
      <input aria-label="field" />
      <textarea aria-label="area" />
    </div>
  );
}

describe("useKeys", () => {
  it("fires on the page but not while typing or with a modifier", async () => {
    const user = userEvent.setup();
    const onJ = vi.fn();
    const { getByLabelText } = render(<Harness onJ={onJ} />);
    await user.keyboard("j");
    expect(onJ).toHaveBeenCalledTimes(1);
    await user.type(getByLabelText("field"), "j");
    await user.type(getByLabelText("area"), "j");
    expect(onJ).toHaveBeenCalledTimes(1);
    await user.click(document.body);
    await user.keyboard("{Control>}j{/Control}");
    expect(onJ).toHaveBeenCalledTimes(1);
    await user.keyboard("x");
    expect(onJ).toHaveBeenCalledTimes(1);
  });

  it("recognises text fields", () => {
    const editable = document.createElement("div");
    editable.contentEditable = "true";
    Object.defineProperty(editable, "isContentEditable", { value: true });
    expect(isTyping(editable)).toBe(true);
    expect(isTyping(document.createElement("select"))).toBe(true);
    expect(isTyping(document.createElement("button"))).toBe(false);
    expect(isTyping(null)).toBe(false);
  });
});
