import React, { forwardRef, useId } from "react";

import { SectionHeading } from "./SectionHeading";

/**
 * A group of a list, in the list's own block (docs/design/look/README.md, "A
 * list is one block"): Under way, To do and Done of a sprint, a day of an activity.
 * It begins with a band as a block does, and takes what SectionHeading takes.
 * Without a title it is what it holds alone: where the only group there is
 * would say what the open tab says.
 */
export const Group = forwardRef(function Group(
  { title = null, id, children, count, attention, note, actions, expanded, onToggle, controls },
  ref,
) {
  const ownId = useId();
  const headingId = id ?? ownId;
  if (title === null) return children;
  return (
    <section className="group" aria-labelledby={headingId} ref={ref}>
      <SectionHeading {...{ id: headingId, title, count, attention, note, actions, expanded, onToggle, controls }} />
      {children}
    </section>
  );
});

/**
 * A part of a block after its first one, with a line over it: the criteria, the
 * facts and the buttons of what is opened. `title` names it where what it holds does not
 * say what it is. `foot` is the last one, with the buttons: it stays in sight while the rest scrolls.
 */
export function Part({ title = null, count, foot = false, children }) {
  const id = useId();
  const named = title !== null;
  const Element = named ? "section" : "div";
  return (
    <Element className={foot ? "part part--foot" : "part"} aria-labelledby={named ? id : undefined}>
      {named ? (
        <h3 className="part__title" id={id}>
          {title}
          {count === undefined ? null : (
            <>
              <span className="visually-hidden"> </span>
              <span className="section-heading__count">{count}</span>
            </>
          )}
        </h3>
      ) : null}
      {children}
    </Element>
  );
}
