import React, { forwardRef } from "react";

import { Icon } from "./Icon";

/**
 * A choice from a list: it looks like an ordinary button that says what was
 * chosen, and as `small` as a small one where it stands among those. `icon`
 * names an icon drawn before what was chosen. A ref reaches the list itself.
 */
export const Select = forwardRef(function Select({ className = "", small = false, icon = null, children, ...rest }, ref) {
  const select = (
    <select ref={ref} className={["field__input", "select", small ? "select--small" : "", className].filter(Boolean).join(" ")} {...rest}>
      {children}
    </select>
  );
  if (!icon) return select;
  return (
    <span className="select-with-icon">
      <Icon name={icon} />
      {select}
    </span>
  );
});
