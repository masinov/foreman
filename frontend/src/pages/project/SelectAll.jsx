import React, { useEffect, useRef } from "react";

import { Checkbox } from "../../ui/Checkbox";

/**
 * Picks every row of a list, or none: at the right of its band, or with `bare`
 * the box alone, over a table's own boxes. `of` names the list; `onToggle(rows,
 * picked)` picks or drops them.
 */
export function SelectAll({ of, rows, selected, onToggle, bare = false }) {
  const box = useRef(null);
  const count = rows.filter((row) => selected.has(row.id)).length;
  const all = rows.length > 0 && count === rows.length;
  useEffect(() => {
    box.current.indeterminate = count > 0 && !all;
  }, [count, all]);
  const tick = <Checkbox ref={box} aria-label={`Select all: ${of}`} checked={all} onChange={() => onToggle(rows, !all)} />;
  if (bare) return tick;
  return (
    <label className="select-all">
      Select all
      {tick}
    </label>
  );
}
