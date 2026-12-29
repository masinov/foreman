import React, { forwardRef, useId } from "react";

import { SectionHeading } from "./SectionHeading";

/**
 * A block of a page: one thing (docs/design/look/README.md, "One thing, one
 * box"). With `title` it begins with its band and takes what SectionHeading
 * takes (`count`, `attention`, `note`, `actions`, `expanded`, `onToggle`,
 * `controls`). A table in it reaches its border; whatever else it holds stands
 * on the title's left edge.
 *
 * `needs` is the block of what waits for a person, the lightest one. With
 * `names` the block is its table alone, whose first column the title names: the
 * names of the others stand in the band. `hideTitle` keeps the heading for
 * assistive technology only, where the open tab already says what this is.
 * Without a title it is the tab's one list, named by `label` if it needs a name:
 * its columns' names are its band. Any other property goes to the element.
 */
export const Section = forwardRef(function Section(
  {
    title = null,
    hideTitle = false,
    needs = false,
    names = false,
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
  const heading = headed ? (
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
  ) : null;
  return (
    <Element
      ref={ref}
      className={["section", headed ? "" : "section--plain", needs ? "section--needs" : "", names ? "section--names" : "", className].filter(Boolean).join(" ")}
      aria-label={title === null ? label : undefined}
      aria-labelledby={title === null ? undefined : headingId}
      {...rest}
    >
      {title !== null && hideTitle ? (
        <h2 className="visually-hidden" id={headingId}>
          {title}
        </h2>
      ) : null}
      {heading}
      {children}
    </Element>
  );
});
