import React from "react";

/**
 * What a list is filtered by (docs/design/look/11-activity.html and
 * 06-findings.html): a line of controls under the title or the tabs, over a
 * line that runs from edge to edge as the tabs' does. Its first control starts
 * on the page's left edge. `actions` are what may be done with the rows a
 * person picked, at its right. A Field with the class `control-line__filter` is
 * as wide as a filter is, and on a phone as wide as the page.
 */
export function ControlLine({ actions = null, children }) {
  return (
    <div className="control-line">
      {children}
      {actions ? <div className="control-line__actions">{actions}</div> : null}
    </div>
  );
}
