import React from "react";

/**
 * Why no step starts today: the project spent what it may in a day while the
 * manager is in charge of it. The sentence is the engine's.
 */
export function DayLimit({ spent }) {
  if (!spent) return null;
  return (
    <p className="notice day-limit" role="status">
      {spent.message}
    </p>
  );
}
