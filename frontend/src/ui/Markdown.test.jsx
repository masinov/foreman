import React from "react";
import { render, screen } from "@testing-library/react";

import { blocksOf, Markdown } from "./Markdown";

describe("Markdown", () => {
  it("draws a quote, and a quote in a quote, without their marks", () => {
    const { container } = render(<Markdown text={"Before.\n> The first `line`.\n> > An older one.\n> - a point\nAfter."} />);
    const [outer, inner] = container.querySelectorAll("blockquote");
    expect(outer).toHaveTextContent("The first line.An older one.a point");
    expect(outer).toContainElement(inner);
    expect(inner).toHaveTextContent("An older one.");
    expect(outer.querySelector("li")).toHaveTextContent("a point");
    expect(container).not.toHaveTextContent(">");
    expect(screen.getByText("After.").closest("blockquote")).toBeNull();
  });

  it("parts two quotes with a line between them, and leaves a mark within a line alone", () => {
    expect(blocksOf("> one\n\n> two").map((block) => block.kind)).toEqual(["quote", "quote"]);
    expect(blocksOf("a > b")).toEqual([{ kind: "paragraph", lines: ["a > b"] }]);
  });
});
