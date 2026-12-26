import { fireEvent, render, screen } from "@testing-library/react";

import { Button } from "./Button";

describe("Button", () => {
  it.each([
    ["ordinary", "button--ordinary"],
    ["primary", "button--primary"],
    ["ghost", "button--ghost"],
    ["danger", "button--danger"],
    ["confirm-danger", "button--confirm-danger"],
  ])("renders the %s variant", (variant, className) => {
    render(<Button variant={variant}>Go</Button>);
    expect(screen.getByRole("button", { name: "Go" })).toHaveClass("button", className);
  });

  it("is as wide as it is high when it holds only an icon, and keeps its name", () => {
    render(
      <Button iconOnly aria-label="Close">
        <svg />
      </Button>,
    );
    expect(screen.getByRole("button", { name: "Close" })).toHaveClass("button--icon-only");
  });

  it("is a non-submitting button that calls onClick", () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Go</Button>);
    const button = screen.getByRole("button", { name: "Go" });
    expect(button).toHaveAttribute("type", "button");
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("has the small size and falls back to ordinary for an unknown variant", () => {
    render(
      <Button variant="loud" small>
        Go
      </Button>,
    );
    expect(screen.getByRole("button")).toHaveClass("button--ordinary", "button--small");
  });
});
