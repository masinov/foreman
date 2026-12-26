import React from "react";

/** Commits, branches, paths, commands and code, and nothing else: Geist Mono, a little smaller than the text around it. */
export function Mono({ quiet = false, className = "", children, ...rest }) {
  const classes = ["mono", quiet ? "mono--quiet" : "", className].filter(Boolean).join(" ");
  return (
    <span className={classes} {...rest}>
      {children}
    </span>
  );
}
