import { render, screen, within } from "@testing-library/react";

import { Page } from "./Page";
import { DetailsGroup, DetailsList, WithDetails } from "./WithDetails";

describe("WithDetails", () => {
  const details = (
    <DetailsGroup title="Details" hideTitle>
      <DetailsList rows={[{ key: "state", term: "State", value: "Running" }, null, { key: "spend", term: "Spend", value: "$1.31" }]} />
    </DetailsGroup>
  );

  it("sets the page's facts beside its main column, which is read first", () => {
    render(<WithDetails details={details}>Main</WithDetails>);
    const aside = screen.getByRole("complementary", { name: "Details" });
    const main = screen.getByText("Main");
    expect(aside).not.toContainElement(main);
    expect(main.compareDocumentPosition(aside) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(aside).getAllByRole("term").map((term) => term.textContent)).toEqual(["State", "Spend"]);
    expect(within(aside).getAllByRole("definition").map((value) => value.textContent)).toEqual(["Running", "$1.31"]);
  });

  it("is named by its label", () => {
    render(
      <WithDetails label="The sprint" details={details}>
        Main
      </WithDetails>,
    );
    expect(screen.getByRole("complementary", { name: "The sprint" }).parentElement).toHaveClass("with-details");
  });
});

describe("what the details column begins with", () => {
  const drawnAs = (display) => {
    vi.spyOn(window, "getComputedStyle").mockReturnValue({ display });
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(390);
  };
  afterEach(() => vi.restoreAllMocks());

  it.each([
    ["grid", "in the column beside the page", true],
    ["block", "over the page's sections once the column is under them", false],
  ])("is, with the layout a %s, %s", (display, _where, inAside) => {
    drawnAs(display);
    render(
      <WithDetails first={<p>Needs you</p>} details={null}>
        <p>Main</p>
      </WithDetails>,
    );
    const first = screen.getByText("Needs you");
    const aside = document.querySelector("aside");
    expect(aside.contains(first)).toBe(inAside);
    if (!inAside) expect(first.compareDocumentPosition(screen.getByText("Main")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe("Page", () => {
  it("is a stack of the page's blocks, and adds no element of its own between them", () => {
    render(
      <Page className="sprint" data-testid="page">
        <h1>Title</h1>
        <WithDetails details={null}>Main</WithDetails>
      </Page>,
    );
    const page = screen.getByTestId("page");
    expect(page).toHaveClass("page-stack", "sprint");
    expect([...page.children].map((child) => child.tagName)).toEqual(["H1", "DIV"]);
  });
});
