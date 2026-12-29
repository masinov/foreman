import React, { createContext, useContext } from "react";
import { createPortal } from "react-dom";

import { Link, useRoute } from "../app/router";
import { normalizePath } from "../app/paths";
import { Waiting } from "./Waiting";

/**
 * Text tabs, on the page itself and on a line as wide as its blocks; the
 * current one has a line of the text's colour. Each tab is a real
 * link, so a tab opens in a new browser tab and has an address.
 *
 * An item is `{ href, label, count?, waiting?, current? }`: `count` is a
 * figure beside the label, `waiting` the white number of what in it waits for a person,
 * which the bar's entry has too; `current` says the tab is the current one where more than one
 * address shows it (a sprint's Tasks as a list or a board). `controls` are
 * the current tab's own controls, on the tab line at its right: what makes something new, and how
 * a list is drawn. What filters a list is in the list's block (ControlLine). `slot` takes the element
 * that TabControls puts them in, for a tab that brings its own. Where there is
 * no room for them beside the tabs they are a row of their own under the line,
 * so the line is always right under the tabs (FOR-F420).
 */
export function Tabs({ label, items, controls = null, slot = null, onBeforeNavigate = null }) {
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
                  {item.count === undefined || item.count === null ? null : (
                    <>
                      <span className="visually-hidden"> </span>
                      <span className="tabs__count">{item.count}</span>
                    </>
                  )}
                  {item.waiting > 0 ? <Waiting count={item.waiting} /> : null}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      {controls || slot ? (
        <div className="tabs__controls" ref={slot}>
          {controls}
        </div>
      ) : null}
    </div>
  );
}

/** The element on the tabs' line that a tab's own controls go to: Tabs' `slot`. */
export const TabSlot = createContext(null);

/** The controls of a tab, put on the tabs' line by the tab itself: what it needs to know of them stays in it. */
export function TabControls({ children }) {
  const slot = useContext(TabSlot);
  return slot ? createPortal(children, slot) : null;
}
