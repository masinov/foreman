import React from "react";

/**
 * Commits, branches, paths, commands and code, and nothing else: Geist Mono, a
 * little smaller than the text around it. `code` sets it on the code's ground,
 * for a command that is something to read by itself.
 */
export function Mono({ quiet = false, code = false, className = "", children, ...rest }) {
  const classes = ["mono", quiet ? "mono--quiet" : "", code ? "mono--code" : "", className].filter(Boolean).join(" ");
  return (
    <span className={classes} {...rest}>
      {children}
    </span>
  );
}
