import React, { createContext, useContext } from "react";
import { createPortal } from "react-dom";

/**
 * Where the frame takes a page's head (app/Shell.jsx): the elements of the top
 * bar for the title and for its state and actions, one over the page for what
 * went wrong, and whether this is a phone. An element is null until the frame
 * is on screen. With no frame around it (undefined) a head is drawn in place.
 */
export const HeadSlots = createContext(undefined);

/**
 * The head of a page (docs/design/look/README.md, "The second round"): its
 * title, the word of its state and its main actions, which the page gives to
 * the top bar. On a phone the bar has room for the title alone: the state and
 * the actions are the page's first line. `children` are what the page says
 * before its first section (a sprint's goal), in the page at every width.
 *
 * With `titleOnPage` the title is over them, whole, and the bar has the way
 * back in its place: a sprint's, which somebody wrote and may be long.
 */
export function PageHead({ title, titleOnPage = false, state = null, actions = null, children = null }) {
  const slots = useContext(HeadSlots);
  const onPage = titleOnPage || !slots;
  const name = <h1 className={titleOnPage ? "page-title page-title--row" : "page-title"}>{title}</h1>;
  const acts =
    state || actions ? (
      <>
        {state ? <div className="page-state">{state}</div> : null}
        {actions ? <div className="page-actions">{actions}</div> : null}
      </>
    ) : null;
  const inBar = slots && !slots.phone;
  const here = inBar ? null : acts;
  return (
    <>
      {slots?.title && !onPage ? createPortal(name, slots.title) : null}
      {inBar && slots.acts && acts ? createPortal(acts, slots.acts) : null}
      {onPage || here || children ? (
        <div className="page-head">
          {here && slots ? <div className="page-head__acts">{here}</div> : null}
          {onPage ? name : null}
          {here && !slots ? <div className="page-head__acts">{here}</div> : null}
          {children}
        </div>
      ) : null}
    </>
  );
}

/**
 * The first row of a page whose title is too long for the top bar, which has
 * its key: a task's. The title, its facts under it, and what may be done.
 */
export function TitleRow({ title, actions = null, children = null }) {
  return (
    <div className="title-row">
      <div className="title-row__words">
        <h1 className="page-title page-title--row">{title}</h1>
        {children}
      </div>
      {actions ? <div className="title-row__actions">{actions}</div> : null}
    </div>
  );
}

/** What an action of the head could not do: said over the page, not in the bar. */
export function HeadNotice({ children }) {
  const slots = useContext(HeadSlots);
  const notice = (
    <p className="notice notice--error" role="alert">
      {children}
    </p>
  );
  if (!slots) return notice;
  return slots.notice ? createPortal(notice, slots.notice) : null;
}
