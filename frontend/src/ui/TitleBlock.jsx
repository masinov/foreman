import React from "react";

import { Icon } from "./Icon";

/** A line of facts, parted by space: `{ key, icon?, value }`, or null for one that is not there. */
export function Facts({ items, className = "" }) {
  const shown = items.filter(Boolean);
  if (!shown.length) return null;
  return (
    <p className={["facts", className].filter(Boolean).join(" ")}>
      {shown.map((fact) => (
        <span className="facts__item" key={fact.key}>
          {fact.icon ? <Icon name={fact.icon} /> : null}
          {fact.value}
        </span>
      ))}
    </p>
  );
}

/**
 * The head of a page (docs/design/look/README.md): its title, under it a line
 * of facts (`facts`, as Facts takes them) or a sentence that says what the page
 * is (`sub`), and at the right what may be done here (`actions`), which goes
 * under them where there is no room. `mark` is a word beside the title;
 * `children` is what else stands in the head, under the facts.
 *
 * It draws no line: the section, the decision or the tabs after it do.
 */
export function TitleBlock({ title, id, mark = null, facts = null, sub = null, actions = null, children = null }) {
  return (
    <div className="title-block">
      <div className="title-block__words">
        <div className="title-block__name">
          <h1 className="page-title" id={id}>
            {title}
          </h1>
          {mark}
        </div>
        {sub ? <p className="title-block__sub">{sub}</p> : null}
        {facts ? <Facts items={facts} /> : null}
        {children}
      </div>
      {actions ? <div className="title-block__actions">{actions}</div> : null}
    </div>
  );
}
