import React from "react";

import { useOptionalNavigate } from "../app/router";

/**
 * A table: one line of column labels, faint lines between rows and none after
 * the last. The text keeps the page's edge; a row's ground, under the pointer
 * or when it is selected, reaches past it.
 *
 * `columns` are `{ key, header, render(row), className?, numeric?, actions? }`;
 * a numeric column is set to the right, header and figures alike. A column of
 * `actions` holds what may be done with a row: it shows when the pointer or
 * the keyboard is in the row, and always on a touch screen. `selected(row)`
 * marks the row a person picked (its control says so to assistive
 * technology; the row is shaded). With `onRowClick(row)` the whole row
 * picks, not only its control. `arrived(row)` marks a row that was not in
 * the list a moment ago, which opens into place instead of jumping in. While
 * `placeholderRows` is a number, that many placeholder rows stand in for the
 * data (callers show them only after 200 ms of loading).
 *
 * With `rowHref(row)` the whole row leads to that page: a plain click
 * anywhere on it that is not on a control of its own goes there. A row's
 * own link stays the way in for the keyboard and for opening a new tab.
 *
 * The table scrolls inside its own container, so the page never scrolls
 * sideways at phone width. With `stacked` nothing is left to scroll to there:
 * each row is a small block, its first cell on a line of its own and every
 * other after its column's header.
 */
const cellClass = (column) =>
  [column.className, column.numeric ? "table__number" : "", column.actions ? "table__actions" : ""].filter(Boolean).join(" ") || undefined;

export function Table({
  caption,
  columns,
  rows = [],
  rowKey = (row) => row.id,
  selected = null,
  onRowClick = null,
  rowHref = null,
  arrived = null,
  isExpanded = null,
  renderExpanded = null,
  hideHeader = false,
  placeholderRows = null,
  stacked = false,
  className = "",
}) {
  const navigate = useOptionalNavigate();
  const classes = ["table", stacked ? "table--stacked" : "", className].filter(Boolean).join(" ");
  const pick = (row) => (event) => {
    if (event.target.closest?.("a, button, input, select, textarea, summary")) return;
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (event.view?.getSelection?.()?.toString()) return;
    onRowClick(row);
  };
  const follow = (row) => (event) => {
    const href = rowHref(row);
    if (!href || !navigate) return;
    if (event.target.closest?.("a, button, input, select, textarea, summary")) return;
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (event.view?.getSelection?.()?.toString()) return;
    navigate(href);
  };
  const placeholders = typeof placeholderRows === "number" && placeholderRows > 0;
  return (
    <div className="table-scroll">
      <table className={classes} aria-busy={placeholders ? "true" : undefined}>
        {caption ? <caption className="visually-hidden">{caption}</caption> : null}
        <thead className={hideHeader ? "visually-hidden" : undefined}>
          <tr>
            {columns.map((column) => (
              <th key={column.key} scope="col" className={cellClass(column)}>
                {column.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {placeholders
            ? Array.from({ length: placeholderRows }, (_, index) => (
                <tr key={`placeholder-${index}`} className="table__placeholder" aria-hidden="true">
                  {columns.map((column) => (
                    <td key={column.key} className={cellClass(column)}>
                      <span className="table__placeholder-bar" />
                    </td>
                  ))}
                </tr>
              ))
            : rows.map((row) => {
                const key = rowKey(row);
                const open = Boolean(isExpanded?.(row) && renderExpanded);
                return (
                  <React.Fragment key={key}>
                    <tr
                      className={
                        [
                          selected?.(row) ? "table__row--selected" : "",
                          onRowClick || rowHref?.(row) ? "table__row--pickable" : "",
                          arrived?.(row) ? "table__row--arrived" : "",
                        ]
                          .filter(Boolean)
                          .join(" ") || undefined
                      }
                      onClick={onRowClick ? pick(row) : rowHref ? follow(row) : undefined}
                    >
                      {columns.map((column) => (
                        <td key={column.key} className={cellClass(column)} data-header={stacked ? column.header : undefined}>
                          {column.render(row)}
                        </td>
                      ))}
                    </tr>
                    {open ? (
                      <tr className="table__detail-row">
                        <td colSpan={columns.length}>{renderExpanded(row)}</td>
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
