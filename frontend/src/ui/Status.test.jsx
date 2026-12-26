import { render, screen } from "@testing-library/react";

import { Status } from "./Status";

describe("Status", () => {
  it("is a word in its colour, with no mark beside it", () => {
    const { container } = render(<Status tone="running">Running</Status>);
    expect(screen.getByText("Running")).toBeInTheDocument();
    expect(container.firstChild).toHaveClass("status", "status--running");
    expect(container.querySelector(".status__dot")).toBeNull();
  });

  it("has a dot where asked, the word carrying the meaning", () => {
    const { container } = render(
      <Status tone="running" dot>
        Working on 2 tasks
      </Status>,
    );
    expect(screen.getByText("Working on 2 tasks")).toBeInTheDocument();
    expect(container.firstChild).toHaveClass("status--running", "status--dot");
    expect(container.querySelector(".status__dot")).toHaveAttribute("aria-hidden", "true");
  });

  it("falls back to idle for an unknown tone", () => {
    const { container } = render(<Status tone="sparkly">Odd</Status>);
    expect(container.firstChild).toHaveClass("status--idle");
  });
});
