import React from "react";

/**
 * How many things wait for a person: a white number, on a block's title, a tab
 * and the entry of the bar that leads there (docs/design/look/README.md, "What
 * waits for a person"). `before` and `after` are for assistive technology.
 */
export function Waiting({ count, before = " ", after = "" }) {
  return (
    <span className="waiting">
      <span className="visually-hidden">{before}</span>
      {count}
      {after ? <span className="visually-hidden">{after}</span> : null}
    </span>
  );
}
