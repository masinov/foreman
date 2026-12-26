import { createRef } from "react";

import { fireEvent, render, screen, within } from "@testing-library/react";

import { Section } from "./Section";

describe("Section", () => {
  it("is a region named by its heading, with its count and its actions on the heading's line", () => {
    render(
      <Section title="Needs you" count={2} attention actions={<button type="button">Add</button>}>
        <p>Rows</p>
      </Section>,
    );
    const section = screen.getByRole("region", { name: /^Needs you/ });
    expect(section).toHaveClass("section");
    expect(section).not.toHaveClass("section--plain");
    expect(within(section).getByRole("heading", { level: 2 })).toHaveTextContent("Needs you");
    expect(within(section).getByText("2")).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Add" })).toBeInTheDocument();
    expect(within(section).getByText("Rows")).toBeInTheDocument();
  });

  it("keeps a hidden heading for assistive technology", () => {
    render(<Section title="Steps" hideTitle id="steps" />);
    const section = screen.getByRole("region", { name: "Steps" });
    expect(section).toHaveAttribute("aria-labelledby", "steps");
    expect(within(section).getByRole("heading", { name: "Steps" })).toHaveClass("visually-hidden");
    expect(section).toHaveClass("section--plain");
  });

  it("is no region without a name, and is named by its label", () => {
    const { rerender } = render(<Section>Text</Section>);
    expect(screen.queryByRole("region")).toBeNull();
    expect(screen.getByText("Text")).toHaveClass("section", "section--plain");
    rerender(<Section label="Activity">Text</Section>);
    expect(screen.getByRole("region", { name: "Activity" })).toBeInTheDocument();
  });

  it("puts its name, its sentence and its actions beside what it holds", () => {
    render(
      <Section beside title="Limits" note="A task that reaches one stops." actions={<button type="button">Add</button>}>
        <p>Fields</p>
      </Section>,
    );
    const group = screen.getByRole("region", { name: "Limits" });
    expect(group).toHaveClass("section--beside");
    const aside = group.querySelector(".section__aside");
    expect(aside).toHaveTextContent("A task that reaches one stops.");
    expect(aside).toContainElement(screen.getByRole("button", { name: "Add" }));
    expect(group.querySelector(".section__body")).toContainElement(screen.getByText("Fields"));
  });

  it("folds from its heading", () => {
    const onToggle = vi.fn();
    render(<Section title="Finished" expanded={false} onToggle={onToggle} />);
    const toggle = screen.getByRole("button", { name: /Finished/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it("gives its element to the page, with any other property", () => {
    const ref = createRef();
    render(<Section ref={ref} title="Steps" className="steps" data-kind="steps" />);
    expect(ref.current).toBe(screen.getByRole("region", { name: "Steps" }));
    expect(ref.current).toHaveClass("section", "steps");
    expect(ref.current).toHaveAttribute("data-kind", "steps");
  });
});
