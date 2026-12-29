import React, { useId } from "react";

import { SectionHeading } from "./SectionHeading";

/**
 * A page that holds one thing: its block in the middle of the page, with
 * `title`, the page's heading, on its band, its form or its sentence, and its
 * one button (`centred-card__submit`) as wide as the block. With `form` it is
 * what somebody who is not signed in sees (docs/design/look/18-sign-in.html), a
 * form with no band: `hideTitle` keeps its heading for assistive technology,
 * where the button already says it, `above` is over it and `foot` a line under it.
 */
export function CentredCard({ title, form = false, hideTitle = false, above = null, foot = null, children }) {
  const titleId = useId();
  return (
    <div className="centred">
      <div className="centred__column">
        {above}
        <section className={form ? "centred-card centred-card--form" : "section centred-card"} aria-labelledby={titleId}>
          {form ? (
            <h1 className={hideTitle ? "visually-hidden" : "centred-card__title"} id={titleId}>
              {title}
            </h1>
          ) : (
            <SectionHeading level={1} id={titleId} title={title} />
          )}
          {children}
        </section>
        {foot ? <p className="centred__foot">{foot}</p> : null}
      </div>
    </div>
  );
}
