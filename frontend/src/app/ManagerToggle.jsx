import React, { forwardRef } from "react";

import { Button } from "../ui/Button";

/**
 * The strip's toggle for the side bar, on every page inside a project:
 * "Manager" on a project or a sprint, "Agent" on a task.
 */
export const ManagerToggle = forwardRef(function ManagerToggle({ open, onToggle, word = "Manager" }, ref) {
  return (
    <Button ref={ref} className="strip__toggle" variant="ghost" icon="panel" aria-pressed={open} onClick={onToggle}>
      <span className="strip__word">{word}</span>
    </Button>
  );
});
