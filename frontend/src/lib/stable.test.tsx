import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useStable } from "./hooks";

describe("useStable", () => {
  it("keeps the first object while the content stays the same", () => {
    const first = { nodes: [1, 2] };
    const { result, rerender } = renderHook(({ value }) => useStable(value), {
      initialProps: { value: first },
    });
    rerender({ value: { nodes: [1, 2] } });
    expect(result.current).toBe(first);
    const changed = { nodes: [1, 2, 3] };
    rerender({ value: changed });
    expect(result.current).toBe(changed);
  });
});
