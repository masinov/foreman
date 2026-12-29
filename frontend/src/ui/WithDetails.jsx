import React from "react";

import { Section } from "./Section";

/**
 * A page's main column and, beside it, the details column
 * (docs/design/look/README.md, "Details column"): 300px, or
 * 400px on a wide page; with `wide` a third of the page, for one that holds lists
 * and not only facts. Its line falls from the line above (the tabs') to the
 * end of the page. Below 1100px of page, and while the side bar is beside the
 * page, it goes under the main column.
 *
 * `children` are the main column's sections, what waits for the reader first;
 * `details` are DetailsGroups. `label` names the column.
 */
export function WithDetails({ details, label = "Details", wide = false, className = "", children }) {
  return (
    <div className={["with-details", wide ? "with-details--wide" : "", className].filter(Boolean).join(" ")}>
      <div className="with-details__main">{children}</div>
      <aside className="with-details__aside" aria-label={label}>
        {details}
      </aside>
    </div>
  );
}

/** A group of the details column, which begins with its band. Takes what Section takes. */
export function DetailsGroup({ className = "", ...section }) {
  return <Section className={["details-group", className].filter(Boolean).join(" ")} {...section} />;
}

/** Facts as label and value, one per row: `{ key, term, value }`, or null for one that is not there. */
export function DetailsList({ rows }) {
  return (
    <dl className="details-list">
      {rows.filter(Boolean).map((row) => (
        <div key={row.key} className="details-list__row">
          <dt>{row.term}</dt>
          <dd>{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}
