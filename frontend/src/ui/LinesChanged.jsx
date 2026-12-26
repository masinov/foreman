import React from "react";

import { Figures } from "./Figures";
import { formatCount } from "./format";

/**
 * "+1,128 −46": how many lines were added and removed, each in its colour. A
 * side with none is left out; with none on either both are said, as "+0 −0".
 */
export function LinesChanged({ added, removed, className = "" }) {
  const plus = Number(added) || 0;
  const minus = Number(removed) || 0;
  return (
    <Figures className={className}>
      {plus || !minus ? <span className="tone-added">+{formatCount(plus)}</span> : null}
      {Boolean(plus) === Boolean(minus) ? " " : null}
      {minus || !plus ? <span className="tone-failed">−{formatCount(minus)}</span> : null}
    </Figures>
  );
}
