import React, { useId } from "react";

/**
 * A page that holds one thing: a raised card in the middle of it
 * (docs/design/look/18-sign-in.html), with its `title` as the page's heading,
 * its form or its sentence, and its one button (`centred-card__submit`) as
 * wide as the card. `hideTitle` keeps the heading for assistive technology,
 * where the button already says it. `above` is over the card and `foot` a
 * quiet line under it.
 */
export function CentredCard({ title, hideTitle = false, above = null, foot = null, children }) {
  const titleId = useId();
  return (
    <div className="centred">
      <div className="centred__column">
        {above}
        <section className="centred-card" aria-labelledby={titleId}>
          <h1 className={hideTitle ? "visually-hidden" : "centred-card__title"} id={titleId}>
            {title}
          </h1>
          {children}
        </section>
        {foot ? <p className="centred__foot">{foot}</p> : null}
      </div>
    </div>
  );
}
