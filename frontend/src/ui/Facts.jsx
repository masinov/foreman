import React from "react";

import { Icon } from "./Icon";

/** A line of facts, parted by space: `{ key, icon?, value }`, or null for one that is not there. */
export function Facts({ items, className = "" }) {
  const shown = items.filter(Boolean);
  if (!shown.length) return null;
  return (
    <p className={["facts", className].filter(Boolean).join(" ")}>
      {shown.map((fact) => (
        <span className="facts__item" key={fact.key}>
          {fact.icon ? <Icon name={fact.icon} /> : null}
          {fact.value}
        </span>
      ))}
    </p>
  );
}
