import React, { forwardRef } from "react";
import { Icon } from "./Icon";

const VARIANTS = new Set(["ordinary", "primary", "ghost", "danger", "confirm-danger"]);

/**
 * A button (docs/design/look/README.md, "Components"): `ordinary`; `primary`,
 * white, what a person is asked to do; `ghost`, words only;
 * `danger`, red words for what stops work or cannot be undone; and
 * `confirm-danger`, the red ground, only on the button that confirms it.
 * `icon` names an icon
 * drawn before the label; `iconOnly` makes the button the icon's square, and
 * its name is then its aria-label.
 */
export const Button = forwardRef(function Button({
  variant = "ordinary",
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
