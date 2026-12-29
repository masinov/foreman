import { render, screen, within } from "@testing-library/react";

import { Facts } from "./Facts";
import { HeadNotice, HeadSlots, PageHead, TitleRow } from "./PageHead";

/** The places the frame gives a page's head, as app/Shell.jsx does. */
function framed(phone, children) {
  const place = () => document.body.appendChild(document.createElement("div"));
  const slots = { title: place(), acts: place(), notice: place(), phone };
  const page = render(<HeadSlots.Provider value={slots}>{children}</HeadSlots.Provider>);
  return { slots, page: page.container };
}

afterEach(() => document.body.replaceChildren());

const head = (
  <PageHead title="Sprint 56" state={<span>Finished</span>} actions={<button type="button">Pause</button>}>
    <p>The goal</p>
  </PageHead>
);

describe("PageHead", () => {
  it("gives the title, the state and the actions to the top bar, and keeps the rest in the page", () => {
    const { slots, page } = framed(false, head);
    expect(within(slots.title).getByRole("heading", { level: 1, name: "Sprint 56" })).toBeInTheDocument();
    expect(within(slots.acts).getByText("Finished")).toBeInTheDocument();
    expect(within(slots.acts).getByRole("button", { name: "Pause" })).toBeInTheDocument();
    expect(page).toHaveTextContent(/^The goal$/);
  });

  it("leaves the state and the actions to the page's first line on a phone", () => {
    const { slots, page } = framed(true, head);
    expect(slots.title).toHaveTextContent("Sprint 56");
    expect(slots.acts).toBeEmptyDOMElement();
    expect(within(page).getByRole("button", { name: "Pause" })).toBeInTheDocument();
    expect(page).toHaveTextContent(/^FinishedPauseThe goal$/);
  });

  it.each([false, true])("leaves a title that may be long to the page, over what it says first (phone: %s)", (phone) => {
    const { slots, page } = framed(
      phone,
      <PageHead title="What Foreman keeps and says is right" titleOnPage state={<span>Working</span>}>
        <p>The goal</p>
      </PageHead>,
    );
    expect(slots.title).toBeEmptyDOMElement();
    expect(within(page).getByRole("heading", { level: 1, name: "What Foreman keeps and says is right" })).toBeInTheDocument();
    expect(page).toHaveTextContent(phone ? /^WorkingWhat Foreman keeps and says is rightThe goal$/ : /^What Foreman keeps and says is rightThe goal$/);
  });

  it("adds nothing to the page where there is only a title", () => {
    const { page } = framed(false, <PageHead title="People" />);
    expect(page).toBeEmptyDOMElement();
  });

  it("is drawn in place where there is no frame", () => {
    const { container } = render(head);
    expect(within(container).getByRole("heading", { level: 1, name: "Sprint 56" })).toBeInTheDocument();
    expect(within(container).getByRole("button", { name: "Pause" })).toBeInTheDocument();
  });

  it("draws nothing until the frame's places are there", () => {
    const slots = { title: null, acts: null, notice: null, phone: false };
    const { container } = render(
      <HeadSlots.Provider value={slots}>
        <PageHead title="People" />
        <HeadNotice>It failed.</HeadNotice>
      </HeadSlots.Provider>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe("HeadNotice", () => {
  it("says what went wrong over the page", () => {
    const { slots, page } = framed(false, <HeadNotice>It failed.</HeadNotice>);
    expect(within(slots.notice).getByRole("alert")).toHaveTextContent("It failed.");
    expect(page).toBeEmptyDOMElement();
  });
});

describe("TitleRow", () => {
  it("is the title with what is under it, and what may be done", () => {
    const { container, rerender } = render(
      <TitleRow title="A booking is kept" actions={<button type="button">Edit</button>}>
        <Facts items={[{ key: "key", value: "HAR-1" }, null, { key: "branch", icon: "branch", value: "feat/a" }]} />
      </TitleRow>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "A booking is kept" })).toBeInTheDocument();
    // A fact that is not there leaves no place empty; its icon says nothing of its own.
    expect([...container.querySelectorAll(".facts__item")].map((fact) => fact.textContent)).toEqual(["HAR-1", "feat/a"]);
    expect(container.querySelector(".facts svg")).toHaveAttribute("aria-hidden", "true");
    expect(within(container.querySelector(".title-row__actions")).getByRole("button", { name: "Edit" })).toBeInTheDocument();
    rerender(<TitleRow title="A booking is kept" />);
    expect(container.querySelector(".title-row__actions")).toBeNull();
  });
});

describe("Facts", () => {
  it("is nothing when there is no fact", () => {
    const { container } = render(<Facts items={[null, false]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
