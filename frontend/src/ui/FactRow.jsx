import React from "react";

/**
 * One item of a list of facts: what it is on the first line; on the second,
 * quiet, what is known about it, and at its end what a user can do about it.
 * The actions are always together, apart from the words, so they read as the
 * row's actions and not as part of the sentence. At phone width they move to
 * a line of their own.
 *
 * `actions` is a list of buttons (or links), shown in order with a dot
 * between them; empty when there is nothing to do.
 */
export function FactRow({ title, detail = null, actions = [], className = "" }) {
  const shown = actions.filter(Boolean);
  const classes = ["fact-row", className].filter(Boolean).join(" ");
  return (
    <div className={classes}>
      <div className="fact-row__title">{title}</div>
      {detail || shown.length ? (
        <div className="fact-row__line">
          {detail ? <span className="fact-row__detail">{detail}</span> : null}
          {shown.length ? (
            <span className="fact-row__actions">
              {shown.map((action, index) => (
                <React.Fragment key={index}>
                  {index ? (
                    <span className="fact-row__dot" aria-hidden="true">
                      ·
                    </span>
                  ) : null}
                  {action}
                </React.Fragment>
              ))}
            </span>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
