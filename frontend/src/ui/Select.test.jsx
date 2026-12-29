import React, { createRef } from "react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Select } from "./Select";

describe("Select", () => {
  it("is the same list with an icon before it and as wide as its choice, reached by its ref", () => {
    const ref = createRef();
    const { container } = render(
      <Select ref={ref} fitted icon="branch" aria-label="Show a task's path" defaultValue="b">
        <option value="a">One</option>
        <option value="b">Two</option>
      </Select>,
    );
    const list = screen.getByRole("combobox", { name: "Show a task's path" });
    expect(ref.current).toBe(list);
    expect(list).toHaveValue("b");
    expect(list).toHaveClass("select--fitted");
    expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });

  it("stands alone without an icon", () => {
    const { container } = render(<Select aria-label="Which"><option>One</option></Select>);
    expect(container.firstChild).toBe(screen.getByRole("combobox", { name: "Which" }));
  });
});
