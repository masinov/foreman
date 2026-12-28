import React, { useLayoutEffect, useRef, useState } from "react";

import { usePhone } from "../app/frame";
import { Button } from "./Button";
import { DetailsGroup } from "./WithDetails";
import { useFocusKept } from "./useFocusKept";

// Narrower than this, a list keeps only what names its rows: the rest is in what is opened.
const ROOM = 700;

/** Whether the list has little room, by its own width: what is opened, the bar and the manager all take from it. */
function useTight(list) {
  const [tight, setTight] = useState(false);
  useLayoutEffect(() => {
    const element = list.current;
    const measure = () => {
      // No width: it is not on screen (a phone, with something opened).
      if (element.clientWidth) setTight(element.clientWidth < ROOM);
    };
    measure();
    if (typeof ResizeObserver !== "function") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [list]);
  return tight;
}

/**
 * A list and, beside it, the one thing opened from it
 * (docs/design/look/06-findings.html and 19-backlog.html). The page's address
 * says which: `item` is its key there, "" for none, and then the list has the
 * whole width. Where there is no room for both (a phone), or the side bar has
 * the place beside the page, what is opened is a page of its own, with `back`
 * (the list's name) leading back to the list.
 *
 * `opened` is what stands beside the list, an OpenedGroup first; `label` names
 * it. `onClose` takes the item out of the address; Escape does the same. A row
 * marks its link with `data-place` (its key): the focus goes to what was
 * opened, and back to its row when that is closed. `children(tight)` draws the
 * list; `tight` says that it has little room.
 */
export function WithOpened({ item, opened, label, back, onClose, children }) {
  const list = useRef(null);
  const aside = useFocusKept();
  // A phone's rows are two lines, with room for all of them.
  const phone = usePhone();
  const tight = useTight(list) && !phone;
  const before = useRef(item);
  const alone = useRef(false);
  const place = useRef(0);

  // Where the list was read to: it is gone from the page while what was opened has the page to itself.
  useLayoutEffect(() => {
    const keep = () => {
      if (!item || getComputedStyle(list.current).display !== "none") place.current = window.scrollY;
    };
    window.addEventListener("scroll", keep, { passive: true });
    return () => window.removeEventListener("scroll", keep);
  }, [item]);

  // The side bar comes and goes beside the page with something open, and the list with it.
  useLayoutEffect(() => {
    if (!item || typeof ResizeObserver !== "function") return undefined;
    const observer = new ResizeObserver(() => {
      const now = getComputedStyle(list.current).display === "none";
      if (now === alone.current) return;
      alone.current = now;
      window.scrollTo?.(0, now ? 0 : place.current);
    });
    observer.observe(list.current);
    return () => observer.disconnect();
  }, [item]);

  useLayoutEffect(() => {
    const was = before.current;
    before.current = item;
    if (item) {
      alone.current = getComputedStyle(list.current).display === "none";
      if (was === item) return;
      if (alone.current) window.scrollTo?.(0, 0);
      aside.current.scrollTop = 0;
      aside.current.focus({ preventScroll: true });
    } else if (was) {
      if (alone.current) window.scrollTo?.(0, place.current);
      const rows = [...list.current.querySelectorAll("[data-place]")];
      const row = rows.find((entry) => entry.dataset.place.toLowerCase() === was.toLowerCase());
      (row ?? list.current).focus({ preventScroll: true });
    }
  }, [item, aside]);

  const closeOnEscape = (event) => {
    if (event.key !== "Escape" || event.defaultPrevented || !item) return;
    event.preventDefault();
    onClose();
  };

  return (
    <div className={item ? "with-details with-opened with-opened--open" : "with-details with-opened"} onKeyDown={closeOnEscape}>
      <div className="with-details__main" ref={list} tabIndex={-1}>
        {children(tight)}
      </div>
      {item ? (
        <aside className="with-details__aside with-opened__aside" aria-label={label} ref={aside} tabIndex={-1}>
          <div className="with-opened__back">
            <Button variant="ghost" icon="chevron-left" onClick={onClose}>
              {back}
            </Button>
          </div>
          {opened}
        </aside>
      ) : null}
    </div>
  );
}

/** What was opened from a list begins with this: its band has the thing's key, a fact at the right and what closes it. */
export function OpenedGroup({ title, fact = null, onClose, children }) {
  return (
    <DetailsGroup
      title={title}
      actions={
        <>
          {fact}
          <Button small iconOnly variant="ghost" icon="close" className="with-opened__close" aria-label="Close" onClick={onClose} />
        </>
      }
    >
      {children}
    </DetailsGroup>
  );
}
