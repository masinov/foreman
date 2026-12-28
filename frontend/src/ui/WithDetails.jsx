import React, { useLayoutEffect, useRef, useState } from "react";

import { Section } from "./Section";

/** Whether the details column is under the main one: the stylesheet decides it by the page's width, and stops being a grid. */
function useColumnUnder(root, watched) {
  const [under, setUnder] = useState(false);
  useLayoutEffect(() => {
    const element = root.current;
    if (!watched || !element) return undefined;
    const measure = () => setUnder(getComputedStyle(element).display === "block" && element.clientWidth > 0);
    measure();
    if (typeof ResizeObserver !== "function") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [root, watched]);
  return under;
}

/**
 * A page's main column and, beside it, the details column
 * (docs/design/look/README.md, "Details column"): 300px, or
 * 400px on a wide page. Its line falls from the line above (the tabs') to the
 * end of the page. Below 1100px of page, and while the side bar is beside the
 * page, it goes under the main column.
 *
 * `children` are the main column's sections; `details` are DetailsGroups.
 * `label` names the column. `first` is what the column begins with and the
 * reader needs first (what waits for them): with the column under the page, it
 * is over the main one's sections.
 */
export function WithDetails({ details, first = null, label = "Details", className = "", children }) {
  const root = useRef(null);
  const under = useColumnUnder(root, Boolean(first));
  return (
    <div ref={root} className={["with-details", className].filter(Boolean).join(" ")}>
      <div className="with-details__main">
        {under ? first : null}
        {children}
      </div>
      <aside className="with-details__aside" aria-label={label}>
        {under ? null : first}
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
