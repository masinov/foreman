import React, { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";

import { Checkbox, Radio } from "./Checkbox";
import { Figures } from "./Figures";
import { Select } from "./Select";

describe("Checkbox and Radio", () => {
  it("are the browser's own controls with one class, so a label and the keyboard work", () => {
    const onChange = vi.fn();
    render(
      <>
        <label>
          <Checkbox onChange={onChange} /> Bash
        </label>
        <label>
          <Radio name="when" /> Now
        </label>
      </>,
    );
    const box = screen.getByRole("checkbox", { name: "Bash" });
    expect(box).toHaveClass("checkbox");
    fireEvent.click(screen.getByText("Bash"));
    expect(box).toBeChecked();
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("radio", { name: "Now" })).toHaveClass("checkbox", "checkbox--radio");
  });

  it("give a page the box itself by its ref, to say that some of its rows are ticked", () => {
    const ref = createRef();
    render(<Checkbox ref={ref} aria-label="All" />);
    ref.current.indeterminate = true;
    expect(screen.getByRole("checkbox", { name: "All" })).toBePartiallyChecked();
  });
});

describe("Select", () => {
  it("is the browser's own list, looks like a field and hands on its ref", () => {
    const ref = createRef();
    const onChange = vi.fn();
    render(
      <Select ref={ref} aria-label="Severity" className="wide" defaultValue="S1" onChange={onChange}>
        <option>S1</option>
        <option>S2</option>
      </Select>,
    );
    const list = screen.getByRole("combobox", { name: "Severity" });
    expect(list).toHaveClass("field__input", "select", "wide");
    expect(ref.current).toBe(list);
    fireEvent.change(list, { target: { value: "S2" } });
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(list).toHaveValue("S2");
  });
});

describe("Figures", () => {
  it("sets a figure in the text's face, not in mono", () => {
    render(<Figures quiet>12 min</Figures>);
    expect(screen.getByText("12 min")).toHaveClass("figures", "figures--quiet");
    expect(screen.getByText("12 min")).not.toHaveClass("mono");
  });
});
