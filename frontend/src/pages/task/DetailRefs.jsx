import React from "react";

import { Link } from "../../app/router";
import { LongText } from "../../ui/LongText";

// How many lines of a title show in the details column before "Show all".
const TITLE_LINES = 2;

/**
 * What the details column names beside a task (another task, a finding, a
 * resource): its key, a link, and where it stands at the right; under them its
 * title. `items` are `{ id, name, href, label, state, title, more }`. `name` is
 * the key, and `label` what a reader who does not see the title hears after it.
 * With `fold` a long title shows two lines, and opens.
 */
export function DetailRefs({ items, fold = false }) {
  return (
    <ul className="detail-refs">
      {items.map((item) => (
        <li key={item.id} className="detail-refs__item">
          <div className="detail-refs__line">
            {item.href ? (
              <Link className="row-link detail-refs__name figures" href={item.href} aria-label={item.label ? `${item.name} ${item.label}` : undefined}>
                {item.name}
              </Link>
            ) : (
              <span className="detail-refs__name figures">{item.name}</span>
            )}{" "}
            {item.state ? <span className="quiet">{item.state}</span> : null}
          </div>
          {item.title ? (
            fold ? (
              <LongText lines={TITLE_LINES} className="detail-refs__title">
                {item.title}
              </LongText>
            ) : (
              <p className="detail-refs__title">{item.title}</p>
            )
          ) : null}
          {item.more}
        </li>
      ))}
    </ul>
  );
}
