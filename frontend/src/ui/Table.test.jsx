import { fireEvent, render, screen, within } from "@testing-library/react";

import { Link, RouterProvider } from "../app/router";

import { stubWidth } from "../testing/phone";
import { CellLine, Table } from "./Table";

const columns = [
  { key: "name", header: "Name", render: (row) => row.name },
  { key: "count", header: "Count", className: "number", render: (row) => row.count },
];
const rows = [
  { id: "a", name: "Alpha", count: 1 },
  { id: "b", name: "Beta", count: 2 },
];

describe("Table", () => {
  it("renders column headers and one row per item", () => {
    render(<Table caption="Things" columns={columns} rows={rows} />);
    const table = screen.getByRole("table", { name: "Things" });
    expect(within(table).getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["Name", "Count"]);
    const bodyRows = within(table).getAllByRole("row").slice(1);
    expect(bodyRows).toHaveLength(2);
    expect(within(bodyRows[1]).getByText("2")).toHaveClass("number");
    expect(table).toHaveClass("table");
    expect(table.parentElement).toHaveClass("table-scroll");
  });

  it("lets a cell take the columns after it, and gives the next cell its own", () => {
    const wide = [
      { key: "name", header: "Name", render: (row) => row.name },
      { key: "said", header: "Said", span: (row) => (row.count === 2 ? 2 : 1), render: (row) => `says ${row.count}` },
      { key: "count", header: "Count", render: (row) => row.count },
      { key: "end", header: "End", render: () => "end" },
    ];
    render(<Table caption="Things" columns={wide} rows={rows} />);
    const [, alpha, beta] = screen.getAllByRole("row");
    expect(within(alpha).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["Alpha", "says 1", "1", "end"]);
    expect(within(beta).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["Beta", "says 2", "end"]);
    expect(within(beta).getAllByRole("cell")[1]).toHaveAttribute("colspan", "2");
  });

  it("can hide its header visually", () => {
    render(<Table caption="Needs you" columns={columns} rows={rows} hideHeader />);
    const table = screen.getByRole("table", { name: "Needs you" });
    // Still there for assistive technology.
    expect(within(table).getAllByRole("columnheader")).toHaveLength(2);
    expect(table.querySelector("thead")).toHaveClass("visually-hidden");
  });

  it("gives each column the width of what it holds, and one that fills room to give way", () => {
    const own = [
      { key: "name", header: "Name", fill: true, render: (row) => row.name },
      { key: "count", header: "Count", render: (row) => row.count },
      { key: "bar", header: "Bar", track: "100px", render: () => null },
      { key: "act", header: "Action", actions: true, render: () => null },
    ];
    render(<Table caption="Things" columns={own} rows={rows} />);
    expect(screen.getByRole("table").style.getPropertyValue("--table-columns")).toBe(
      "minmax(var(--column-min-width), max-content) auto 100px minmax(max-content, auto)",
    );
  });

  it("leaves a share after the text that ends a row, and what is over to a title with nothing to share it", () => {
    const tracks = (columns) => {
      const { unmount } = render(<Table caption="Things" columns={columns.map((column, key) => ({ key, header: `${key}`, render: () => null, ...column }))} rows={rows} />);
      const said = screen.getByRole("table").style.getPropertyValue("--table-columns");
      unmount();
      return said;
    };
    expect(tracks([{}, { wraps: true }, {}])).toBe("auto minmax(auto, var(--column-text-width)) auto auto");
    expect(tracks([{ fill: true }, { numeric: true }, { numeric: true }])).toBe(
      "minmax(var(--column-min-width), 1fr) minmax(max-content, auto) minmax(var(--column-figure-width), max-content)",
    );
  });

  it("opens a phone's row to the columns two lines have no room for, and shows them as columns elsewhere", () => {
    const wide = [...columns, { key: "note", header: "Note", phone: "opened", render: (row) => `About ${row.name}` }];
    const { unmount } = render(<Table caption="Things" columns={wide} rows={rows} />);
    expect(screen.getByRole("columnheader", { name: "Note" })).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
    unmount();

    stubWidth(390);
    try {
      render(<Table caption="Things" columns={wide} rows={rows} />);
      expect(screen.queryByText("About Alpha")).toBeNull();
      const more = screen.getByRole("button", { name: "More of Alpha" });
      expect(more).toHaveAttribute("aria-expanded", "false");
      fireEvent.click(more);
      expect(more).toHaveAttribute("aria-expanded", "true");
      expect(screen.getByText("Note").nextElementSibling).toHaveTextContent("About Alpha");
      expect(screen.queryByText("About Beta")).toBeNull();
      fireEvent.click(more);
      expect(screen.queryByText("About Alpha")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("says which column fills, which value stands beside a phone row's first, and cuts a line only in a CellLine", () => {
    render(
      <Table
        caption="Things"
        columns={[
          { key: "name", header: "Name", fill: true, render: (row) => <CellLine className="mine">{row.name}</CellLine> },
          { key: "count", header: "Count", phone: "beside", render: (row) => row.count },
        ]}
        rows={rows}
      />,
    );
    expect(screen.getByText("Alpha")).toHaveClass("cell-line", "mine");
    expect(screen.getByText("Alpha").closest("td")).toHaveClass("table__fill", "table__cell--main");
    expect(screen.getByText("1")).toHaveClass("table__cell--beside");
  });

  it("marks the column of a row's buttons, which show on hover, on focus and on touch", () => {
    render(<Table caption="Things" columns={[...columns, { key: "act", header: "Action", actions: true, render: () => <button type="button">Act</button> }]} rows={rows} />);
    const button = screen.getAllByRole("button", { name: "Act" })[0];
    expect(button.closest("td")).toHaveClass("table__actions");
    expect(screen.getByText("1").closest("td")).not.toHaveClass("table__actions");
  });

  it("renders placeholder rows instead of data while asked to", () => {
    render(<Table caption="Things" columns={columns} rows={rows} placeholderRows={3} />);
    const table = screen.getByRole("table", { name: "Things" });
    expect(table).toHaveAttribute("aria-busy", "true");
    expect(table.querySelectorAll("tbody tr.table__placeholder")).toHaveLength(3);
    expect(screen.queryByText("Alpha")).toBeNull();
  });

  it("shades the row a user selected", () => {
    render(<Table caption="Things" columns={columns} rows={rows} selected={(row) => row === rows[1]} />);
    const bodyRows = screen.getByRole("table", { name: "Things" }).querySelectorAll("tbody tr");
    expect(bodyRows[0]).not.toHaveClass("table__row--selected");
    expect(bodyRows[1]).toHaveClass("table__row--selected");
  });

  it("leads the whole row to its page, but leaves a control in it to do its own job", () => {
    window.history.replaceState({}, "", "/dashboard");
    const pressed = vi.fn();
    const linked = [
      { key: "name", header: "Name", render: (row) => <Link href={`/dashboard/things/${row.id}`}>{row.name}</Link> },
      { key: "act", header: "Act", render: () => <button type="button" onClick={pressed}>Act</button> },
      { key: "count", header: "Count", render: (row) => row.count },
    ];
    render(
      <RouterProvider browser={window}>
        <Table caption="Things" columns={linked} rows={rows} rowHref={(row) => (row.id === "a" ? `/dashboard/things/${row.id}` : null)} />
      </RouterProvider>,
    );
    const [first, second] = within(screen.getByRole("table", { name: "Things" })).getAllByRole("row").slice(1);
    expect(first).toHaveClass("table__row--pickable");
    expect(second).not.toHaveClass("table__row--pickable");

    fireEvent.click(within(first).getByRole("button", { name: "Act" }));
    expect(pressed).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe("/dashboard");

    fireEvent.click(within(second).getByText("2"));
    expect(window.location.pathname).toBe("/dashboard");

    fireEvent.click(within(first).getByText("1"));
    expect(window.location.pathname).toBe("/dashboard/things/a");
  });

  it("names a value's column beside it where the headers are not over it, and no other's", () => {
    const own = [columns[0], { ...columns[1], phone: "labelled" }];
    const { rerender } = render(<Table caption="Things" columns={own} rows={rows} />);
    const named = () => within(screen.getAllByRole("row")[1]).getAllByRole("cell").map((cell) => cell.dataset.header);
    expect(named()).toEqual([undefined, "Count"]);

    rerender(<Table caption="Things" columns={own} rows={rows} phoneRows={false} />);
    expect(named()).toEqual([undefined, undefined]);
  });

  it("stays on the page when the room around a row's menu items is pressed", () => {
    window.history.replaceState(null, "", "/dashboard");
    const menu = { key: "menu", header: "Actions", render: () => <div role="menu" aria-label="Actions" /> };
    render(
      <RouterProvider browser={window}>
        <Table caption="Things" columns={[...columns, menu]} rows={rows} rowHref={(row) => `/dashboard/things/${row.id}`} />
      </RouterProvider>,
    );
    fireEvent.click(screen.getAllByRole("menu")[0]);
    expect(window.location.pathname).toBe("/dashboard");
  });

  it("says where each value goes in a phone's two-line row: the first column leads unless another does", () => {
    const placed = (table) => [...table.querySelectorAll("tbody tr:first-child td")].map((cell) => [cell.className, cell.dataset.header]);
    const { unmount } = render(<Table caption="Things" columns={columns} rows={rows} />);
    expect(screen.getByRole("table")).toHaveClass("table--lines");
    expect(placed(screen.getByRole("table"))).toEqual([["table__cell--main", undefined], ["number", undefined]]);
    unmount();
    const own = [
      { key: "pick", header: <input type="checkbox" aria-label="Every thing" />, phone: "pick", render: () => null },
      { key: "name", header: "Name", phone: "main", render: (row) => row.name },
      { key: "count", header: "Count", phone: "labelled", render: (row) => row.count },
      { key: "state", header: "State", phone: "end", render: () => "Open" },
    ];
    render(<Table caption="Things" columns={own} rows={rows} />);
    expect(placed(screen.getByRole("table"))).toEqual([
      ["table__cell--pick", undefined],
      ["table__cell--main", undefined],
      ["table__cell--labelled", "Count"],
      ["table__cell--end", undefined],
    ]);
    // What picks every row has its words on a phone, where the other headers are not seen.
    const pickAll = screen.getByRole("checkbox", { name: "Every thing" }).closest("th");
    expect(pickAll).toHaveClass("table__cell--pick");
    expect(pickAll).toHaveAttribute("data-header", "Select all");
  });

  it("says of a column where it stands on a phone: first under the title, or a line of its own", () => {
    const steps = [
      { key: "when", header: "When", render: () => "10:42" },
      { key: "name", phone: "main", header: "Step", render: (row) => row.name },
      { key: "state", header: "Result", phone: "first", render: () => "Passed" },
      { key: "act", header: "Decide", phone: "line", render: () => "Accept" },
    ];
    render(<Table caption="Steps" columns={steps} rows={rows} />);
    const table = screen.getByRole("table");
    expect(within(table).getByText("Alpha").closest("td")).toHaveClass("table__cell--main");
    expect(within(table).getAllByText("Passed")[0].closest("td")).toHaveClass("table__cell--first");
    expect(within(table).getAllByText("Accept")[0].closest("td")).toHaveClass("table__cell--line");
  });

  it("says under a row's values what the row has to say, in the row itself", () => {
    render(<Table caption="Things" columns={columns} rows={rows} below={(row) => (row.name === "Alpha" ? <p>It runs.</p> : null)} />);
    const row = screen.getByText("Alpha").closest("tr");
    const said = within(row).getByText("It runs.").closest("td");
    expect(said).toHaveClass("table__below");
    expect(said).toHaveAttribute("colspan", String(columns.length - 1));
    expect(document.querySelectorAll(".table__below")).toHaveLength(1);
  });

  it("stays a table on a phone when it is told to", () => {
    render(<Table caption="Things" columns={columns} rows={rows} phoneRows={false} />);
    expect(screen.getByRole("table")).not.toHaveClass("table--lines");
  });
});
