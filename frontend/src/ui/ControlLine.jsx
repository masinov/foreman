import React from "react";

import { Button } from "./Button";

/**
 * What a list is filtered by: the first row of the list's own block, before its
 * groups or its columns' names (docs/design/look/README.md, "A list is one
 * block"). `label` says what it filters. It stays when nothing matches. `actions` are what may be done
 * with the rows a person picked, or a fact of the list, at its right. A Field with the class `control-line__filter` is
 * as wide as a filter is, and on a phone as wide as the block.
 */
export function ControlLine({ label, actions = null, children }) {
  return (
    <div className="control-line" role="search" aria-label={label}>
      {children}
      {actions ? <div className="control-line__actions">{actions}</div> : null}
    </div>
  );
}

/** One of a few, each a button: the one that is on looks pressed. An option is `{ key, label }`; `label` says what they choose. */
export function FilterGroup({ label, options, chosen, onChoose }) {
  return (
    <div className="filter-group" role="group" aria-label={label}>
      {options.map((option) => (
        <Button
          key={option.key}
          variant="ghost"
          className="filter-group__option"
          aria-pressed={option.key === chosen}
          onClick={() => onChoose(option.key)}
        >
          {option.label}
        </Button>
      ))}
    </div>
  );
}
