import React, { forwardRef } from "react";

/** A choice from a list: it looks like an ordinary button that says what was chosen. A ref reaches the list itself. */
export const Select = forwardRef(function Select({ className = "", children, ...rest }, ref) {
  return (
    <select ref={ref} className={["field__input", "select", className].filter(Boolean).join(" ")} {...rest}>
      {children}
    </select>
  );
});
