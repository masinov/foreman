import React, { forwardRef, useId } from "react";

import { SectionHeading } from "./SectionHeading";

/**
 * A part of a page, under a line that runs from edge to edge of it
 * (docs/design/look/README.md, "The idea"). The first one under the tabs has no
 * line of its own: the tabs' line is there.
 *
 * With `title` it has a heading, and takes what SectionHeading takes (`count`,
 * `attention`, `note`, `actions`, `expanded`, `onToggle`, `controls`).
 * `hideTitle` keeps the heading for assistive technology only, where the page
 * already says what this is. Without a title it is a plain part of the page (a
 * table right under its tabs), named by `label` if it needs a name. Any other
 * property goes to the element.
 */
export const Section = forwardRef(function Section(
  {
    title = null,
    hideTitle = false,
    id,
    label,
    count,
    attention,
    note,
    actions,
    expanded,
    onToggle,
    controls,
    className = "",
    children,
    ...rest
  },
  ref,
) {
  const ownId = useId();
  const headingId = id ?? ownId;
  const headed = title !== null && !hideTitle;
  const Element = title !== null || label ? "section" : "div";
  return (
    <Element
      ref={ref}
      className={["section", headed ? "" : "section--plain", className].filter(Boolean).join(" ")}
      aria-label={title === null ? label : undefined}
      aria-labelledby={title === null ? undefined : headingId}
      {...rest}
    >
      {title !== null && hideTitle ? (
        <h2 className="visually-hidden" id={headingId}>
          {title}
        </h2>
      ) : null}
      {headed ? (
        <SectionHeading
          id={headingId}
          title={title}
          count={count}
          attention={attention}
          note={note}
          actions={actions}
          expanded={expanded}
          onToggle={onToggle}
          controls={controls}
        />
      ) : null}
      {children}
    </Element>
  );
});
