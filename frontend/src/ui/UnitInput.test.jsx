import { render, screen } from "@testing-library/react";

import { UnitInput } from "./UnitInput";

const over = () => document.querySelector(".unit-input__over");

describe("UnitInput", () => {
  it("shows the unit after the value and leaves it out of the value and of what is read aloud", () => {
    render(<UnitInput aria-label="Give up after" unit="minutes" value="40" onChange={() => {}} />);
    expect(screen.getByLabelText("Give up after")).toHaveValue("40");
    expect(over()).toHaveTextContent("40 minutes");
    expect(over()).toHaveAttribute("aria-hidden", "true");
  });

  it("says one of a unit, and no unit for an empty field", () => {
    const { rerender } = render(<UnitInput aria-label="Keep runs" unit="days" value="1" onChange={() => {}} />);
    expect(over()).toHaveTextContent(/1 day$/);
    rerender(<UnitInput aria-label="Keep runs" unit="days" value="" placeholder="Forever" onChange={() => {}} />);
    expect(over()).toBeNull();
    expect(screen.getByPlaceholderText("Forever")).toBeInTheDocument();
  });
});
