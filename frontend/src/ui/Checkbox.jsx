import React, { forwardRef } from "react";

/** A box to tick. Its words are the label around it, or its aria-label. A ref reaches the box itself. */
export const Checkbox = forwardRef(function Checkbox({ className = "", ...rest }, ref) {
  return <input ref={ref} type="checkbox" className={["checkbox", className].filter(Boolean).join(" ")} {...rest} />;
});

/** One of several: the check box's look, round. */
export const Radio = forwardRef(function Radio({ className = "", ...rest }, ref) {
  return <input ref={ref} type="radio" className={["checkbox", "checkbox--radio", className].filter(Boolean).join(" ")} {...rest} />;
});
