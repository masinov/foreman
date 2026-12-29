import { render, screen } from "@testing-library/react";

import { Status } from "./Status";

describe("Status", () => {
  it("is a word in its colour, with no mark beside it", () => {
    const { container } = render(<Status tone="running">Running</Status>);
    expect(screen.getByText("Running")).toBeInTheDocument();
    expect(container.firstChild).toHaveClass("status", "status--running");
    expect(container.firstChild.children).toHaveLength(1);
  });

  it("falls back to idle for an unknown tone", () => {
    const { container } = render(<Status tone="sparkly">Odd</Status>);
    expect(container.firstChild).toHaveClass("status--idle");
  });
});
