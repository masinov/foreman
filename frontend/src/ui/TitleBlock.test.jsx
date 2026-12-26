import { render, screen, within } from "@testing-library/react";

import { Facts, TitleBlock } from "./TitleBlock";

describe("TitleBlock", () => {
  it("is the page's title, a line of facts and what may be done here", () => {
    render(
      <TitleBlock
        title="A booking is kept"
        id="page-title"
        mark={<span>Finished</span>}
        facts={[{ key: "key", value: "HAR-1" }, null, { key: "branch", icon: "branch", value: "feat/a" }]}
        actions={<button type="button">Edit</button>}
      />,
    );
    const title = screen.getByRole("heading", { level: 1, name: "A booking is kept" });
    expect(title).toHaveAttribute("id", "page-title");
    const block = title.closest(".title-block");
    // The word beside the title is not in its name.
    expect(within(block).getByText("Finished").parentElement).toContainElement(title);
    // A fact that is not there leaves no place empty; its icon says nothing of its own.
    expect([...block.querySelectorAll(".facts__item")].map((fact) => fact.textContent)).toEqual(["HAR-1", "feat/a"]);
    expect(block.querySelector(".facts svg")).toHaveAttribute("aria-hidden", "true");
    expect(within(block.querySelector(".title-block__actions")).getByRole("button", { name: "Edit" })).toBeInTheDocument();
  });

  it("has a sentence and more under the title, and no empty row where there is nothing to do", () => {
    render(
      <TitleBlock title="People" sub="Who may open Foreman">
        <p>More</p>
      </TitleBlock>,
    );
    const block = screen.getByRole("heading", { level: 1 }).closest(".title-block");
    expect(within(block).getByText("Who may open Foreman")).toBeInTheDocument();
    expect(within(block).getByText("More")).toBeInTheDocument();
    expect(block.querySelector(".title-block__actions")).toBeNull();
    expect(block.querySelector(".facts")).toBeNull();
  });
});

describe("Facts", () => {
  it("is nothing when there is no fact", () => {
    const { container } = render(<Facts items={[null, false]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
