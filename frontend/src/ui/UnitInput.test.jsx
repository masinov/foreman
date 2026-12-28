import { render, screen } from "@testing-library/react";

import { UnitInput } from "./UnitInput";

const over = () => document.querySelector(".unit-input__unit");

describe("UnitInput", () => {
  it("shows the unit in the field and leaves it out of the value and of what is read aloud", () => {
    render(<UnitInput aria-label="Give up after" unit="minutes" value="40" onChange={() => {}} />);
    expect(screen.getByLabelText("Give up after")).toHaveValue("40");
    expect(over()).toHaveTextContent("minutes");
    expect(over()).toHaveAttribute("aria-hidden", "true");
  });

  it("says one of a unit, and the unit of an empty field too", () => {
    const { rerender } = render(<UnitInput aria-label="Keep runs" unit="days" value="1" onChange={() => {}} />);
    expect(over()).toHaveTextContent(/^day$/);
    rerender(<UnitInput aria-label="Keep runs" unit="days" value="" placeholder="Forever" onChange={() => {}} />);
    expect(over()).toHaveTextContent(/^days$/);
    expect(screen.getByPlaceholderText("Forever")).toBeInTheDocument();
  });
});
