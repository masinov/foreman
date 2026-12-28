import React from "react";

/** "1 minute", "40 minutes": the unit as it is said of what is typed. */
function unitWords(unit, value) {
  return value.trim() === "1" && unit.endsWith("s") ? unit.slice(0, -1) : unit;
}

/**
 * A field for a number, with its unit at the field's right end: "150  USD".
 * The unit is drawn over the field and is not part of its value, and stands
 * there while the field is empty and shows its `placeholder` ("No limit") too.
 * Who does not see it needs the unit in the field's label or description.
 * Other props go to the input.
 */
export function UnitInput({ unit, value, className = "", ...rest }) {
  return (
    <span className="unit-input">
      <input className={["field__input", className].filter(Boolean).join(" ")} type="text" value={value} {...rest} />
      <span className="unit-input__unit" aria-hidden="true">
        {unitWords(unit, value)}
      </span>
    </span>
  );
}
