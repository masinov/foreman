import React, { useEffect, useId, useRef, useState } from "react";

import { workWords } from "../pages/shared/workWords";
import { Icon } from "../ui/Icon";
import { paths } from "./paths";
import { Link } from "./router";

/**
 * The project's name at the head of its tree, and the list it opens: every
 * project with what it is doing and what waits for the person, a field to find
 * one, and All projects (navigation question 5).
 *
 * The list is a small dialog, not a menu: it holds a text field. The arrow
 * keys move between the field and the projects, Enter in the field opens the
 * first project found, and Escape closes it and gives the focus back.
 */
export function ProjectSwitcher({ projects, project, onOpen }) {
  const [open, setOpen] = useState(false);
  const [find, setFind] = useState("");
  const root = useRef(null);
  const trigger = useRef(null);
  const field = useRef(null);
  const listId = useId();

  useEffect(() => {
    if (!open) return undefined;
    field.current?.focus();
    function onPointer(event) {
      if (!root.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener("mousedown", onPointer);
    return () => document.removeEventListener("mousedown", onPointer);
  }, [open]);

  function toggle() {
    if (!open) {
      setFind("");
      onOpen?.();
    }
    setOpen(!open);
  }

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  const wanted = find.trim().toLowerCase();
  const found = projects.filter((entry) => entry.name.toLowerCase().includes(wanted));

  function onKeyDown(event) {
    if (!open) return;
    if (event.key === "Escape") {
      // Only the list closes: the drawer it may be in stays.
      event.preventDefault();
      close();
      return;
    }
    const links = [...root.current.querySelectorAll(".switcher__choice")];
    if (event.key === "Enter" && event.target === field.current) {
      event.preventDefault();
      if (wanted && found.length) links[0].click();
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const stops = [field.current, ...links];
    const step = event.key === "ArrowDown" ? 1 : -1;
    stops[(stops.indexOf(document.activeElement) + step + stops.length) % stops.length].focus();
  }

  function onBlur(event) {
    if (event.relatedTarget && !root.current?.contains(event.relatedTarget)) setOpen(false);
  }

  function onClick(event) {
    // A choice the application followed; a new tab leaves the list open.
    if (event.target.closest("a") && event.defaultPrevented) close();
  }

  return (
    <div className="switcher" ref={root} onKeyDown={onKeyDown} onBlur={onBlur}>
      <button
        type="button"
        ref={trigger}
        className="switcher__trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={`Project: ${project.name}. Change project`}
        title={project.name}
        onClick={toggle}
      >
        <span className="switcher__name">{project.name}</span>
        <Icon name="updown" />
      </button>
      {open ? (
        <div className="switcher__list" id={listId} role="dialog" aria-label="Change project" onClick={onClick}>
          <input
            ref={field}
            type="search"
            className="field__input switcher__find"
            placeholder="Find a project"
            aria-label="Find a project"
            value={find}
            onChange={(event) => setFind(event.target.value)}
          />
          <ul className="switcher__projects" aria-label="Projects">
            {found.map((entry) => {
              const { tone, text } = workWords(entry.work);
              return (
                <li key={entry.id}>
                  <Link
                    className="switcher__choice"
                    href={paths.project(entry.id)}
                    aria-current={entry.id === project.id ? "true" : undefined}
                  >
                    <span className={`status status--${tone}`}>
                      <span className="status__dot" aria-hidden="true" />
                    </span>
                    <span className="switcher__words">
                      <span className="switcher__project">{entry.name}</span>
                      <span className="visually-hidden">, </span>
                      <span className="switcher__doing">{text}</span>
                    </span>
                    {entry.needs_you > 0 ? (
                      <span className="node__count node__count--attention">
                        <span className="visually-hidden">, </span>
                        {entry.needs_you}
                        <span className="visually-hidden"> need you</span>
                      </span>
                    ) : null}
                  </Link>
                </li>
              );
            })}
          </ul>
          <p className="switcher__none" role="status">
            {found.length ? "" : `No project matches “${find.trim()}”.`}
          </p>
          <Link className="switcher__choice switcher__all" href={paths.workspace()}>
            All projects
          </Link>
        </div>
      ) : null}
    </div>
  );
}
