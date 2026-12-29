import React, { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { readKey } from "../api/find";
import { useDelayedFlag } from "../api/useResource";
import { Icon } from "../ui/Icon";
import { plural } from "../ui/format";
import { FIND_KEYS } from "./findKeys";
import { FoundList } from "./found";
import { useRoute } from "./router";
import { useFound } from "./useFound";

function noneWords(text, byKey) {
  return byKey ? `Nothing has the key ${readKey(text)?.key ?? text}.` : `No title has “${text}”.`;
}

/** The id of the found thing that has the focus, or null. */
function heldIn(root) {
  const active = document.activeElement;
  return root?.contains(active) ? (active.dataset.found ?? null) : null;
}

/**
 * The search in the top bar (docs/design/dashboard-v7/README.md, "Second
 * round"; navigation question 18): a key opens the thing at once, words
 * list the titles that have them, the current project's first.
 *
 * What is found are links, as in the project switcher: the arrow keys move
 * between the field and them, Enter in the field opens the first, and Escape
 * empties the field, then leaves it (`onLeave`, which says whether it took the
 * focus somewhere). The frame moves the focus to the page once one is chosen.
 *
 * Where there is little room it is its icon, and it opens as it takes the
 * focus; on a phone over the whole top bar, with a button that closes it.
 */
export function Find({ projects, project, fieldRef, onLeave, phone }) {
  const { pathname, query } = useRoute();
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const root = useRef(null);
  const listId = useId();
  const { wanted, asked, found } = useFound(text, projects, project, () => heldIn(root.current));
  // Enter pressed on a key before its answer came: it opens when it comes.
  const [entered, setEntered] = useState(null);

  const current = found.text === asked && found.done;
  const slow = useDelayedFlag(Boolean(asked) && !current, 400);
  const shown = open && Boolean(asked) && (found.text !== "" || slow);
  const count = found.groups.reduce((sum, group) => sum + group.total, 0);
  let says = "";
  if (slow) says = "Looking…";
  else if (current && !found.error) says = count ? `${plural(count, "match", "matches")}.` : noneWords(found.text, found.byKey);
  const search = query.toString();
  const here = search ? `${pathname}?${search}` : pathname;

  const links = () => [...(root.current?.querySelectorAll(".found__link") ?? [])];

  useEffect(() => {
    if (!open) return undefined;
    function onPointer(event) {
      if (!root.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener("mousedown", onPointer);
    return () => document.removeEventListener("mousedown", onPointer);
  }, [open]);

  // A result that had the focus and is no longer found (its project is gone
  // from the person's) gives it to the field. Read while rendering on purpose:
  // once React has removed the link, the document no longer says it had it.
  const held = heldIn(root.current);
  useLayoutEffect(() => {
    if (held && shown && document.activeElement === document.body) fieldRef.current?.focus();
  });

  useEffect(() => {
    if (!entered || !current || !shown) return;
    setEntered(null);
    if (entered === found.text && found.byKey) links()[0]?.click();
  }, [entered, current, shown, found]);

  function type(event) {
    setText(event.target.value);
    setEntered(null);
    setOpen(true);
  }

  function onKeyDown(event) {
    const inField = event.target === fieldRef.current;
    if (event.key === "Escape") {
      if (text || !inField) {
        event.preventDefault();
        setText("");
        setEntered(null);
        setOpen(false);
        fieldRef.current?.focus();
      } else if (onLeave?.()) {
        event.preventDefault();
      }
      return;
    }
    if (event.key === "Enter" && inField) {
      if (event.nativeEvent.isComposing) return;
      event.preventDefault();
      setOpen(true);
      if (shown && found.text === wanted && links().length) links()[0].click();
      else if (readKey(wanted)) setEntered(wanted);
      return;
    }
    if (!shown || (event.key !== "ArrowDown" && event.key !== "ArrowUp")) return;
    event.preventDefault();
    const stops = [fieldRef.current, ...links()];
    const step = event.key === "ArrowDown" ? 1 : -1;
    stops[(stops.indexOf(document.activeElement) + step + stops.length) % stops.length].focus();
  }

  function onBlur(event) {
    if (event.relatedTarget && !root.current?.contains(event.relatedTarget)) {
      setOpen(false);
      setEntered(null);
    }
  }

  function onClick(event) {
    // A choice the application followed; a new tab leaves the list open.
    if (!event.defaultPrevented || !event.target.closest("a")) return;
    setText("");
    setOpen(false);
  }

  function close() {
    setText("");
    setEntered(null);
    setOpen(false);
    if (!onLeave?.()) document.activeElement?.blur();
  }

  return (
    <div className="find" role="search" aria-label="All of Foreman" ref={root} onKeyDown={onKeyDown} onBlur={onBlur} onClick={onClick}>
      <Icon name="search" className="find__icon" />
      <input
        ref={fieldRef}
        type="search"
        className="field__input find__field"
        placeholder="Search"
        aria-label="Search"
        aria-keyshortcuts={FIND_KEYS}
        aria-controls={shown ? listId : undefined}
        autoComplete="off"
        spellCheck={false}
        value={text}
        onChange={type}
        onFocus={() => setOpen(true)}
      />
      {text ? null : (
        <kbd className="kbd find__key" aria-hidden="true">
          /
        </kbd>
      )}
      {phone ? (
        <button type="button" className="strip__menu find__close" aria-label="Close search" onClick={close}>
          <Icon name="close" />
        </button>
      ) : null}
      <div className="find__list" id={listId} hidden={!shown}>
        {shown
          ? found.groups.map(({ project: of, items, total }) => (
              <section key={of.id} className="find__group" aria-labelledby={`${listId}-${of.id}`}>
                <p className="find__project" id={`${listId}-${of.id}`}>
                  {of.name}
                </p>
                <FoundList items={items} here={here} labelledBy={`${listId}-${of.id}`} />
                {total > items.length ? (
                  <p className="find__note">
                    {items.length} of {total}. More words narrow it.
                  </p>
                ) : null}
              </section>
            ))
          : null}
        {shown && found.error ? (
          <p className="find__note tone-failed" role="alert">
            {found.error}
          </p>
        ) : null}
        {shown && says && (slow || !count) ? (
          <p className="find__note" aria-hidden="true">
            {says}
          </p>
        ) : null}
      </div>
      {/* There from the moment the field is used, so that what comes into it is read out. */}
      {open ? (
        <p className="visually-hidden" role="status">
          {shown ? says : ""}
        </p>
      ) : null}
    </div>
  );
}
