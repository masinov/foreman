import React from "react";

/**
 * Keys, times, counts, durations and amounts: in the text's own face, with
 * figures of one width, so they line up under each other.
 */
export function Figures({ quiet = false, className = "", children, ...rest }) {
  const classes = ["figures", quiet ? "figures--quiet" : "", className].filter(Boolean).join(" ");
  return (
    <span className={classes} {...rest}>
      {children}
    </span>
  );
}
