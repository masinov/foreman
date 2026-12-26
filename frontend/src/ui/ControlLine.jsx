import React from "react";

/**
 * What a page without tabs is filtered by (docs/design/look/11-activity.html):
 * a line of controls under the title, over a line that runs from edge to edge
 * as the tabs' does. Its first control starts on the page's left edge.
 */
export function ControlLine({ children }) {
  return <div className="control-line">{children}</div>;
}
