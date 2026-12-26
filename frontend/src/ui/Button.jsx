import React, { forwardRef } from "react";
import { Icon } from "./Icon";

const VARIANTS = new Set(["ordinary", "primary", "ghost", "danger", "confirm-danger"]);

/**
 * A control button (docs/design/look/09-components.html): `ordinary`;
 * `primary`, the thing to do, at most one in a view; `ghost`, words only;
 * `danger`, red words for what stops work or cannot be undone; and
 * `confirm-danger`, the red ground, only on the button that confirms it.
 * `small` is the size inside a row and beside tabs. `icon` names an icon
 * drawn before the label; `iconOnly` makes the button the icon's square, and
 * its name is then its aria-label.
 */
export const Button = forwardRef(function Button({
  variant = "ordinary",
  small = false,
  iconOnly = false,
  type = "button",
  icon = null,
  className = "",
  children,
  ...rest
}, ref) {
  const resolved = VARIANTS.has(variant) ? variant : "ordinary";
  const classes = [
    "button",
    `button--${resolved}`,
    small ? "button--small" : "",
    iconOnly ? "button--icon-only" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <button ref={ref} type={type} className={classes} {...rest}>
      {icon ? <Icon name={icon} /> : null}
      {children}
    </button>
  );
});
