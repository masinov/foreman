import React from "react";

import { Link, useRoute } from "../app/router";
import { normalizePath } from "../app/paths";

/**
 * Text tabs over a line that runs to the edges of the page; the current one
 * has a line of the text's colour. Each tab is a real
 * link, so a tab opens in a new browser tab and has an address.
 *
 * An item is `{ href, label, count?, attention?, current? }`: `count` is a
 * figure beside the label, amber when `attention` says it counts what waits for
 * a person; `current` says the tab is the current one where more than one
 * address shows it (a sprint's Tasks as a list or a board). `controls` are
 * the current tab's own controls, on the tab line at its right. Where there is
 * no room for them beside the tabs they are a row of their own under the line,
 * so the line is always right under the tabs (FOR-F420).
 */
export function Tabs({ label, items, controls = null, onBeforeNavigate = null }) {
  const { pathname } = useRoute();
  const current = normalizePath(pathname);
  return (
    <div className="tabs">
      <nav className="tabs__nav" aria-label={label}>
        <ul className="tabs__list">
          {items.map((item) => {
            const selected = item.current ?? normalizePath(item.href) === current;
            return (
              <li key={item.href} className="tabs__item">
                <Link
                  href={item.href}
                  className={["tabs__link", selected ? "tabs__link--current" : ""].filter(Boolean).join(" ")}
                  aria-current={selected ? "page" : undefined}
                  onClick={(event) => {
                    if (!selected && onBeforeNavigate && onBeforeNavigate(item.href) === false) {
                      event.preventDefault();
                    }
                  }}
                >
                  {item.label}
                  {item.count !== undefined && item.count !== null ? (
                    <>
                      <span className="visually-hidden"> </span>
                      <span className={item.attention && item.count > 0 ? "tabs__count tabs__count--attention" : "tabs__count"}>{item.count}</span>
                    </>
                  ) : null}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      {controls ? <div className="tabs__controls">{controls}</div> : null}
    </div>
  );
}
