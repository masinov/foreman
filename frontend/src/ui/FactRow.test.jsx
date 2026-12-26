import React from "react";
import { render, screen } from "@testing-library/react";

import { FactRow } from "./FactRow";

describe("a fact row", () => {
  it("puts what it is first, then what is known, then the actions together at the end", () => {
    const { container } = render(
      <FactRow
        title="docs/a.md"
        detail="Named at a4c45fa · changed"
        actions={[
          <button key="see" type="button">
            See what changed
          </button>,
          <button key="read" type="button">
            Mark as read
          </button>,
        ]}
      />,
    );
    const row = container.querySelector(".fact-row");
    expect(row.querySelector(".fact-row__title")).toHaveTextContent("docs/a.md");
    const line = row.querySelector(".fact-row__line");
    expect(line.querySelector(".fact-row__detail")).toHaveTextContent("Named at a4c45fa · changed");
    const actions = line.querySelector(".fact-row__actions");
    expect([...actions.querySelectorAll("button")].map((button) => button.textContent)).toEqual(["See what changed", "Mark as read"]);
    // Distance parts them, not a character.
    expect(actions).not.toHaveTextContent("·");
  });

  it("has no second line when nothing is known and nothing can be done", () => {
    const { container } = render(<FactRow title="tests/test_a.py" actions={[null]} />);
    expect(container.querySelector(".fact-row__line")).toBeNull();
    expect(screen.getByText("tests/test_a.py")).toBeInTheDocument();
  });
});
