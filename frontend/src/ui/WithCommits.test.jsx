import { render, screen } from "@testing-library/react";

import { WithCommits } from "./WithCommits";

describe("WithCommits", () => {
  it("sets the commits a sentence names in mono, and nothing else", () => {
    const { container } = render(<WithCommits text="186 tests passed in 12 s at 6332732, not 1234567" commits={["6332732aa00", null]} />);
    expect(container).toHaveTextContent("186 tests passed in 12 s at 6332732, not 1234567");
    expect([...container.querySelectorAll(".mono")].map((item) => item.textContent)).toEqual(["6332732"]);
  });

  it("is the sentence as it is when no commit is known", () => {
    render(<WithCommits text="at 6332732" />);
    expect(screen.getByText("at 6332732")).not.toHaveClass("mono");
  });
});
