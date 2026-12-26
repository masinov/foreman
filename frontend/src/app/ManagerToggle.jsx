import React from "react";

import { Button } from "../ui/Button";

/**
 * The strip's toggle for the side bar, on every page inside a project:
 * "Manager" on a project or a sprint, "Agent" on a task.
 */
export function ManagerToggle({ open, onToggle, word = "Manager" }) {
  return (
    <Button className="strip__toggle" variant="ghost" small icon="panel" aria-pressed={open} onClick={onToggle}>
      <span className="strip__word">{word}</span>
    </Button>
  );
}
