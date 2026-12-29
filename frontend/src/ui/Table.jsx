import React, { useCallback, useState } from "react";

import { usePhone } from "../app/frame";
import { useOptionalNavigate } from "../app/router";
import { Button } from "./Button";
import { DetailsList } from "./WithDetails";

/**
 * A table: its columns named once, and rows parted by space. A row runs from
 * border to border of the block that holds the table, its text on the block's
 * left edge. The columns are a grid the rows share: each is as wide as
 * what it holds, and what is left is shared so that no value is far from the
 * one it belongs to (tracksOf).
 *
 * `columns` are `{ key, header, render(row), className?, numeric?, fill?,
 * actions?, atEnd?, wraps?, track? }`; a numeric column is set to the right, header and figures
 * alike. A `fill` column holds the long text (a title): it is as wide as the
 * longest one, and gives way first where there is no room, so what is in a
 * CellLine there is cut with an ellipsis at the column's end. One that `wraps`
 * holds a list or a sentence, long in some rows and short in others: it goes on
 * on a second line, so that a short one is not far from what follows it. `track` is a
 * column's width as a grid says it, for tables that stand under one another
 * with the same columns. A column of
 * `actions` holds what may be done with a row: it shows when the pointer or
 * the keyboard is in the row, and always on a touch screen; what is `atEnd` stands
 * at the row's end too, and shows always. `selected(row)`
 * marks the row a person picked (its control says so to assistive
 * technology; the row is shaded). With `onRowClick(row)` the whole row
 * picks, not only its control. `arrived(row)` marks a row that was not in
 * the list a moment ago, which opens into place instead of jumping in.
 * `finished(row)` marks what is finished, in secondary text, and `running(row)`
 * what runs now, a blue row. While
 * `placeholderRows` is a number, that many placeholder rows stand in for the
 * data (callers show them only after 200 ms of loading).
 *
 * A column's `span(row)` is how many columns its cell takes in that row, over the
 * ones after it, which are then left out: a sentence where the row has nothing
 * else to say. `below(row)` is what a row says under its values, from its second
 * column to its end, or nothing. `compact` is a short list to pick from: rows of 30px.
 *
 * With `rowHref(row)` the whole row leads to that page: a plain click
 * anywhere on it that is not on a control of its own goes there. A row's
 * own link stays the way in for the keyboard and for opening a new tab.
 *
 * At phone width a row is two lines: what it is about, then the rest beside
 * each other. A column's `phone` says where its value goes: "main" on the
 * first line (the first column, when none says so), "pick" the control before
 * it (the column's own, which picks every row, stands over the list as "Select
 * all"), "beside" at the right of the first (a date), "end" at the right of the
 * second (a status), "labelled" on the second after its header, for a figure
 * that says nothing alone, "rest" takes the width
 * the others leave of the second line (an address, a path), "opened" under the row when it is opened there (a
 * button at the right of its first line opens it, named by `rowName(row)`): what
 * two lines have no room for. With `phoneRows="labels"` the first line is a short
 * name and, beside it, its "value", with "end" at its right; the rest stand
 * under the value (a task's steps, docs/design/look/08). With
 * `phoneRows={false}` a table that fits a phone stays a table. The table scrolls inside its own container, so
 * the page never scrolls sideways.
 */
const cellClass = (column) =>
  [
    column.className,
    column.numeric ? "table__number" : "",
    column.fill ? "table__fill" : "",
    column.atEnd ? "table__end" : "",
    column.actions ? "table__actions" : "",
    column.phone ? `table__cell--${column.phone}` : "",
  ]
    .filter(Boolean)
    .join(" ") || undefined;

/**
 * One line of a cell, cut with an ellipsis where the column ends and never
 * before; at phone width it is read whole, unless `cutOnPhone` says that the
 * row opens to it. Its links and `.cell-line__text` give way; whatever else is
 * in it keeps its width. `whole` shows all of it, on as many lines as it needs,
 * while its row is open. With `title` its link is what the row is about, and goes on
 * on a second line before it is cut.
 */
export function CellLine({ className = "", whole = false, cutOnPhone = false, title = false, children, ...rest }) {
  const classes = ["cell-line", whole ? "cell-line--whole" : "", title ? "cell-line--title" : "", cutOnPhone ? "cell-line--cut" : "", className];
  return (
    <span className={classes.filter(Boolean).join(" ")} {...rest}>
      {children}
    </span>
  );
}

// What a click in a row is meant for when it is not the row: a control, and all
// of a menu opened in it, the room around its items too.
const OF_ITS_OWN = "a, button, input, select, textarea, summary, [role=menu]";

/** For the `track`s of a row that goes on after its date with buttons: who and when stand together, and what is left is before the buttons, at the row's end. */
export const BESIDE = "max-content";
export const REST_BEFORE = "minmax(max-content, 1fr)";

/** For the `track` of a short text among few columns: a share of a wide window would leave it far from what follows. */
export const NEAR = "minmax(auto, var(--column-near-width))";

/** For the `track` of a title beside values that share what it leaves: it takes its room first, up to the length of a long one. */
export const TITLE_FIRST = "minmax(var(--column-min-width), var(--column-title-width))";

const SHARES = "auto";
const TITLE = "minmax(var(--column-min-width), max-content)";
const TITLE_AND_REST = "minmax(var(--column-min-width), 1fr)";
const LONG = "minmax(auto, var(--column-text-width))";
const FIGURE = "minmax(var(--column-figure-width), max-content)";
const AS_WIDE = "max-content";
const AS_WIDE_AND_SHARES = "minmax(max-content, auto)";

/**
 * The widths of the columns: what a column says, else by what it holds. Figures
 * and buttons keep their own width, so that those after the last text stand
 * together at the row's end. The columns of text share what is left, and one
 * share stands before that end, or after the last text where nothing follows
 * it: few columns would stand far apart. With no text to share it the title
 * takes it.
 */
function tracksOf(columns) {
  const isText = (column) => !column.track && !column.wraps && !column.fill && !column.numeric && !column.actions && !column.atEnd && column.phone !== "pick";
  const shared = columns.some((column) => isText(column) || /fr|auto/.test(column.track));
  const endsRow = (column) => Boolean(column.numeric || column.actions || column.atEnd);
  const end = columns.length - [...columns].reverse().findIndex((column) => !endsRow(column));
  const tracks = columns.map((column, index) => {
    if (column.track) return column.track;
    if (column.wraps) return LONG;
    if (column.fill) return shared ? TITLE : TITLE_AND_REST;
    if (isText(column)) return SHARES;
    if (index === end) return AS_WIDE_AND_SHARES;
    return column.numeric ? FIGURE : AS_WIDE;
  });
  // A column that takes what is left leaves nothing to share, only a gap at the row's end.
  const taken = columns.some((column) => /\dfr/.test(column.track));
  if (shared && !taken && end === columns.length) tracks.push(SHARES);
  return tracks.join(" ");
}

const withMain = (columns) =>
  columns.some((column) => column.phone === "main")
    ? columns
    : columns.map((column, index) => (index === 0 ? { ...column, phone: "main" } : column));

/** The cells of a row: every column, less those the one before them spans. */
function cellsOf(columns, row) {
  const cells = [];
  for (let at = 0; at < columns.length; ) {
    const span = columns[at].span?.(row) ?? 1;
    cells.push({ column: columns[at], span });
    at += span;
  }
  return cells;
}

export function Table({
  caption,
  columns: given,
  rows = [],
  rowKey = (row) => row.id,
  rowName = (row) => row.name,
  selected = null,
  onRowClick = null,
  rowHref = null,
  arrived = null,
  finished = null,
  running = null,
  isExpanded = null,
  renderExpanded = null,
  below = null,
  hideHeader = false,
  placeholderRows = null,
  phoneRows = true,
  compact = false,
  className = "",
}) {
  const navigate = useOptionalNavigate();
  const lines = Boolean(phoneRows);
  const labels = lines && phoneRows === "labels";
  const narrow = usePhone();
  // The rows opened to what two lines have no room for, by key.
  const [opened, setOpened] = useState(() => new Set());
  const under = lines && narrow ? given.filter((column) => column.phone === "opened") : [];
  const toggle = (key) =>
    setOpened((all) => {
      const next = new Set(all);
      if (!next.delete(key)) next.add(key);
      return next;
    });
  const more = {
    key: "opens",
    header: <span className="visually-hidden">More</span>,
    phone: "opens",
    render: (row) => (
      <Button
        iconOnly
        variant="ghost"
        icon={opened.has(rowKey(row)) ? "chevron-up" : "chevron-down"}
        aria-expanded={opened.has(rowKey(row))}
        aria-label={`More of ${rowName(row)}`}
        onClick={() => toggle(rowKey(row))}
      />
    ),
  };
  const shown = under.length ? [...given.filter((column) => !under.includes(column)), more] : given;
  const columns = lines ? withMain(shown) : shown;
  const classes = ["table", lines ? "table--lines" : "", labels ? "table--labels" : "", compact ? "table--compact" : "", className].filter(Boolean).join(" ");
  const pick = (row) => (event) => {
    if (event.target.closest?.(OF_ITS_OWN)) return;
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (event.view?.getSelection?.()?.toString()) return;
    onRowClick(row);
  };
  const follow = (row) => (event) => {
    const href = rowHref(row);
    if (!href || !navigate) return;
    if (event.target.closest?.(OF_ITS_OWN)) return;
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (event.view?.getSelection?.()?.toString()) return;
    navigate(href);
  };
  const tracks = tracksOf(columns);
  const layOut = useCallback((element) => element?.style.setProperty("--table-columns", tracks), [tracks]);
  const placeholders = typeof placeholderRows === "number" && placeholderRows > 0;
  return (
    <div className="table-scroll">
      <table role="table" ref={layOut} className={classes} aria-busy={placeholders ? "true" : undefined}>
        {caption ? <caption className="visually-hidden">{caption}</caption> : null}
        <thead role="rowgroup" className={hideHeader ? "visually-hidden" : undefined}>
          <tr role="row">
            {columns.map((column) => (
              <th key={column.key} role="columnheader" scope="col" className={cellClass(column)} data-header={lines && column.phone === "pick" ? "Select all" : undefined}>
                {column.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody role="rowgroup">
          {placeholders
            ? Array.from({ length: placeholderRows }, (_, index) => (
                <tr key={`placeholder-${index}`} className="table__placeholder" aria-hidden="true">
                  {columns.map((column) => (
                    <td key={column.key} role="cell" className={cellClass(column)}>
                      <span className="table__placeholder-bar" />
                    </td>
                  ))}
                </tr>
              ))
            : rows.map((row) => {
                const key = rowKey(row);
                const open = Boolean(isExpanded?.(row) && renderExpanded);
                const belowIt = below?.(row) ?? null;
                const said = under.length && opened.has(key) ? under.map((column) => ({ key: column.key, term: column.header, value: column.render(row) })) : [];
                return (
                  <React.Fragment key={key}>
                    <tr
                      role="row"
                      className={
                        [
                          selected?.(row) ? "table__row--selected" : "",
                          onRowClick || rowHref?.(row) ? "table__row--pickable" : "",
                          arrived?.(row) ? "table__row--arrived" : "",
                          finished?.(row) ? "table__row--finished" : "",
                          running?.(row) ? "table__row--running" : "",
                        ]
                          .filter(Boolean)
                          .join(" ") || undefined
                      }
                      onClick={onRowClick ? pick(row) : rowHref ? follow(row) : undefined}
                    >
                      {cellsOf(columns, row).map(({ column, span }) => (
                        <td key={column.key} role="cell" colSpan={span > 1 ? span : undefined} className={cellClass(column)} data-header={lines && column.phone === "labelled" ? column.header : undefined}>
                          {column.render(row)}
                        </td>
                      ))}
                      {belowIt ? (
                        <td role="cell" colSpan={columns.length - 1} className="table__below">
                          {belowIt}
                        </td>
                      ) : null}
                    </tr>
                    {said.length ? (
                      <tr role="row" className="table__detail-row">
                        <td role="cell" colSpan={columns.length}>
                          <DetailsList rows={said.filter((item) => item.value !== null && item.value !== "")} />
                        </td>
                      </tr>
                    ) : null}
                    {open ? (
                      <tr role="row" className="table__detail-row">
                        <td role="cell" colSpan={columns.length}>{renderExpanded(row)}</td>
                      </tr>
                    ) : null}
                  </React.Fragment>
                );
              })}
        </tbody>
      </table>
    </div>
  );
}
