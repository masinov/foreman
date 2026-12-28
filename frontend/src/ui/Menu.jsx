import React, { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { Link } from "../app/router";
import { Caret } from "./Caret";
import { Icon } from "./Icon";

/**
 * A menu behind a button. It opens on click and on Enter, Space or the
 * arrow keys; arrow keys, Home and End move between items; Escape and a
 * click outside close it; choosing an item or Escape returns focus to the
 * button.
 *
 * `label` names the menu; the button is named by `trigger` (its content) or
 * `triggerLabel`. `caret` false leaves out its angle, where the button is an
 * icon or a line of its own. Other props go to the button.
 *
 * `items` are `{ key, label, detail?, icon?, shortcut?, href?, onSelect?,
 * current?, danger?, divider? }`. An item with `href` is a link (it can open
 * in a new tab); otherwise `onSelect` runs. `current` marks the item the
 * person is on. What cannot be undone is `danger`, and comes last after a line
 * (`divider`). `shortcut` is the key that does the same, shown at the right;
 * the page listens for it.
 *
 * In a table or beside a list, which scroll inside themselves and would cut the
 * list off, the list floats over the page beside its button, on the side that has room for it.
 */
export function Menu({ label, trigger, triggerLabel, items, className = "", triggerClassName = "", caret = true, ...triggerProps }) {
  const [open, setOpen] = useState(false);
  const [focusIndex, setFocusIndex] = useState(0);
  const [towardsStart, setTowardsStart] = useState(false);
  const rootRef = useRef(null);
  const triggerRef = useRef(null);
  const listRef = useRef(null);
  const itemRefs = useRef([]);
  const menuId = useId();

  function openAt(index) {
    // A trigger in the right half of the window opens its list leftwards,
    // so the list stays on the page wherever the trigger ends up.
    const box = triggerRef.current?.getBoundingClientRect();
    setTowardsStart(Boolean(box) && box.left + box.width / 2 > window.innerWidth / 2);
    setFocusIndex(index);
    setOpen(true);
  }

  function selectableIndexes() {
    return items.reduce((acc, item, idx) => (item.kind === "heading" || item.kind === "note" ? acc : [...acc, idx]), []);
  }

  function startIndex() {
    const current = items.findIndex((item) => item.current && item.kind !== "heading" && item.kind !== "note");
    if (current >= 0) return current;
    const selectable = selectableIndexes();
    return selectable.length ? selectable[0] : -1;
  }

  function close({ refocus = true } = {}) {
    setOpen(false);
    if (refocus) triggerRef.current?.focus();
  }

  // Before the focus moves into the list: it must be shown by then.
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!open || !list?.showPopover || !rootRef.current.closest(".table-scroll, .with-opened__aside")) return undefined;
    list.setAttribute("popover", "manual");
    list.classList.add("menu__list--floating");
    list.showPopover();
    function place() {
      const button = triggerRef.current.getBoundingClientRect();
      const { offsetWidth: width, offsetHeight: height } = list;
      const gap = 4;
      const below = button.bottom + gap;
      const above = button.top - gap - height;
      const top = below + height > window.innerHeight && above >= 0 ? above : below;
      const left = towardsStart ? button.right - width : button.left;
      list.style.setProperty("--menu-top", `${top}px`);
      list.style.setProperty("--menu-left", `${Math.max(gap, Math.min(left, window.innerWidth - width - gap))}px`);
    }
    place();
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [open, towardsStart]);

  useEffect(() => {
    if (open && focusIndex >= 0) itemRefs.current[focusIndex]?.focus();
  }, [open, focusIndex]);

  useEffect(() => {
    if (!open) return undefined;
    function handlePointer(event) {
      if (rootRef.current && !rootRef.current.contains(event.target)) setOpen(false);
    }
    document.addEventListener("mousedown", handlePointer);
    return () => document.removeEventListener("mousedown", handlePointer);
  }, [open]);

  function handleTriggerKeyDown(event) {
    // A list of notes alone leaves the focus here, and closes from here.
    if (event.key === "Escape" && open) {
      event.preventDefault();
      close();
      return;
    }
    const selectable = selectableIndexes();
    if (!selectable.length) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (open) {
        const target = focusIndex >= 0 ? focusIndex : startIndex();
        itemRefs.current[target]?.focus();
      } else {
        openAt(startIndex());
      }
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      openAt(selectable[selectable.length - 1]);
    }
  }

  function handleMenuKeyDown(event) {
    const selectable = selectableIndexes();
    if (!selectable.length) {
      if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
      return;
    }
    const pos = selectable.indexOf(focusIndex);
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        setFocusIndex(selectable[(pos + 1) % selectable.length]);
        break;
      case "ArrowUp":
        event.preventDefault();
        setFocusIndex(selectable[(pos <= 0 ? selectable.length : pos) - 1]);
        break;
      case "Home":
        event.preventDefault();
        setFocusIndex(selectable[0]);
        break;
      case "End":
        event.preventDefault();
        setFocusIndex(selectable[selectable.length - 1]);
        break;
      case "Escape":
        event.preventDefault();
        close();
        break;
      case "Tab":
        setOpen(false);
        break;
      default:
    }
  }

  function choose(item) {
    item.onSelect?.();
    close();
  }

  return (
    <div className={["menu", className].filter(Boolean).join(" ")} ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className={["menu__trigger", triggerClassName].filter(Boolean).join(" ")}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={triggerLabel}
        {...triggerProps}
        onClick={() => {
          if (triggerProps.disabled || items.length === 0) return;
          if (open) close({ refocus: false });
          else openAt(startIndex());
        }}
        onKeyDown={handleTriggerKeyDown}
      >
        {trigger}
        {caret && !triggerProps.disabled ? <Caret /> : null}
      </button>
      {open ? (
        <ul ref={listRef} className={towardsStart ? "menu__list menu__list--end" : "menu__list"} role="menu" id={menuId} aria-label={label} onKeyDown={handleMenuKeyDown}>
          {items.map((item, index) => {
            if (item.kind === "heading") {
              return (
                <li key={item.key} role="presentation" className="menu__heading">
                  {item.label}
                </li>
              );
            }
            if (item.kind === "note") {
              return (
                <li key={item.key} role="presentation" className="menu__note">
                  {item.label}
                </li>
              );
            }
            const content = (
              <>
                {item.icon ? <Icon name={item.icon} /> : null}
                <span className="menu__label">{item.label}</span>
                {item.detail !== undefined && item.detail !== null ? (
                  <span className="menu__detail">{item.detail}</span>
                ) : null}
                {item.shortcut ? (
                  <kbd className="kbd" aria-hidden="true">
                    {item.shortcut}
                  </kbd>
                ) : null}
              </>
            );
            const shared = {
              ref: (element) => {
                itemRefs.current[index] = element;
              },
              role: "menuitem",
              "aria-keyshortcuts": item.shortcut || undefined,
              tabIndex: index === focusIndex ? 0 : -1,
              className: [
                "menu__item",
                item.current ? "menu__item--current" : "",
                item.danger ? "menu__item--danger" : "",
              ].filter(Boolean).join(" "),
              "aria-current": item.current ? "page" : undefined,
              onMouseEnter: () => setFocusIndex(index),
            };
            return (
              <li key={item.key} role="none" className={item.divider ? "menu__divider" : undefined}>
                {item.href ? (
                  <Link href={item.href} {...shared} onClick={() => close({ refocus: false })}>
                    {content}
                  </Link>
                ) : (
                  <button
                    type="button"
                    {...shared}
                    onClick={() => choose(item)}
                  >
                    {content}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}

/** What else may be done here, behind an icon: the last of a group of buttons. `ghost` draws the icon alone. */
export function MoreMenu({ label, triggerLabel = "More", small = false, ghost = false, className = "", ...menu }) {
  return (
    <Menu
      label={label}
      className={className}
      caret={false}
      trigger={<Icon name="more" />}
      triggerLabel={triggerLabel}
      title={triggerLabel}
      triggerClassName={[ghost ? "menu__trigger--ghost" : "menu__trigger--button", "menu__trigger--icon", small ? "menu__trigger--small" : ""].filter(Boolean).join(" ")}
      {...menu}
    />
  );
}
