import React from "react";

/** "1 minute", "40 minutes": the unit as it stands after what is typed. */
function unitWords(unit, value) {
  return value.trim() === "1" && unit.endsWith("s") ? unit.slice(0, -1) : unit;
}

/**
 * A field for a number, with its unit right after what is typed: "40 minutes".
 * The unit is drawn over the field and is not part of its value; an empty
 * field shows its `placeholder` ("No limit") and no unit. Who does not see it
 * needs the unit in the field's label or description. Other props go to the
 * input.
 */
export function UnitInput({ unit, value, className = "", ...rest }) {
  return (
    <span className="unit-input">
      <input className={["field__input", className].filter(Boolean).join(" ")} type="text" value={value} {...rest} />
      {value ? (
        <span className="unit-input__over" aria-hidden="true">
          <span className="unit-input__typed">{value}</span> {unitWords(unit, value)}
        </span>
      ) : null}
    </span>
  );
}
