import { fireEvent, render, screen, within } from "@testing-library/react";
import { vi } from "vitest";

import { ControlLine, FilterGroup } from "./ControlLine";
import { Group, Part } from "./Group";
import { Section } from "./Section";

describe("a list with a filter and groups", () => {
  it("is one block: the filter is its first row, and each group is a region with a band", () => {
    render(
      <Section label="Tasks of the backlog">
        <ControlLine label="Filter the backlog" actions={<button type="button">Plan</button>}>
          <input aria-label="Filter tasks" />
        </ControlLine>
        <Group title="To accept" count={2} attention>
          <p>Requests</p>
        </Group>
        <Group title="Accepted" count={11}>
          <p>Work</p>
        </Group>
      </Section>,
    );
    const block = screen.getByRole("region", { name: "Tasks of the backlog" });
    expect(document.querySelectorAll(".section")).toHaveLength(1);
    const filter = within(block).getByRole("search", { name: "Filter the backlog" });
    expect(block.firstElementChild).toBe(filter);
    expect(within(filter).getByRole("button", { name: "Plan" })).toBeInTheDocument();
    const group = within(block).getByRole("region", { name: "To accept 2" });
    expect(group).toHaveClass("group");
    expect(within(group).getByRole("heading", { level: 2 })).toHaveTextContent("To accept");
    expect(within(group).getByText("Requests")).toBeInTheDocument();
    expect(within(block).getByRole("region", { name: "Accepted 11" })).toBeInTheDocument();
  });

  it("has no band for its only group, which would say what the tab says", () => {
    render(
      <Section label="Tasks of the backlog">
        <Group>
          <p>Work</p>
        </Group>
      </Section>,
    );
    expect(screen.getByRole("region").firstElementChild).toHaveTextContent("Work");
    expect(screen.queryByRole("heading")).toBeNull();
  });

  it("folds a group from its band", () => {
    const onToggle = vi.fn();
    render(<Group title="Earlier notes" expanded={false} onToggle={onToggle} />);
    fireEvent.click(screen.getByRole("button", { name: "Earlier notes" }));
    expect(onToggle).toHaveBeenCalledTimes(1);
  });
});

describe("FilterGroup", () => {
  it("says which one is on, and which was chosen", () => {
    const onChoose = vi.fn();
    const options = [
      { key: "all", label: "All" },
      { key: "problems", label: "Problems" },
    ];
    render(<FilterGroup label="Show" options={options} chosen="all" onChoose={onChoose} />);
    const group = within(screen.getByRole("group", { name: "Show" }));
    expect(group.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
    expect(group.getByRole("button", { name: "Problems" })).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(group.getByRole("button", { name: "Problems" }));
    expect(onChoose).toHaveBeenCalledWith("problems");
  });
});

describe("Part", () => {
  it("is a region where it has a title, and no more than a part of the block where it has none", () => {
    render(
      <Section title="FOR-31">
        <Part title="Acceptance criteria" count={2}>
          <p>Each of them</p>
        </Part>
        <Part foot>
          <button type="button">Plan</button>
        </Part>
      </Section>,
    );
    const block = screen.getByRole("region", { name: "FOR-31" });
    const criteria = within(block).getByRole("region", { name: "Acceptance criteria 2" });
    expect(within(criteria).getByRole("heading", { level: 3 })).toHaveTextContent("Acceptance criteria");
    expect(within(block).getAllByRole("region")).toHaveLength(1);
    expect(block.lastElementChild).toHaveClass("part--foot");
  });
});
