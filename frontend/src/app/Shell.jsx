import React, { cloneElement, useEffect, useMemo, useRef, useState } from "react";

import { wrapTab } from "../ui/focus";
import { holdPage } from "../ui/holdPage";
import { Icon } from "../ui/Icon";
import { Logo } from "../ui/Logo";
import { HeadSlots } from "../ui/PageHead";
import { Bar } from "./Bar";
import { Find } from "./Find";
import { BAR_HIDDEN_KEY, SideOverContext, usePhone, useSideOver } from "./frame";
import { asksToFind } from "./findKeys";
import { Path } from "./Path";
import { paths } from "./paths";
import { useRememberedFlag } from "./remembered";
import { Link } from "./router";

/**
 * The frame every page sits in (docs/design/dashboard-v7/README.md, "Second
 * round"): the bar on the left, the top bar (the path of a page inside
 * another, the page's title with its state and actions, the search and the side
 * bar's toggle), the page, and the side bar's slot. The page fills its part of
 * the top bar through PageHead (HeadSlots).
 *
 * On a wide screen the bar is a column, and hiding it is remembered in this
 * browser. On a phone it is a drawer over the page, opened from the top bar, and
 * nothing about it is remembered. `onDrawerOpen` lets the application put the
 * side bar's sheet away first: the two are never open at once.
 *
 * `/` and Ctrl+K go to the search from any page.
 */
export function Shell({ navigation, toggle = null, side = null, sideOpen = false, sideLabel = "Manager", onDrawerOpen, children }) {
  const phone = usePhone();
  const [hidden, setHidden] = useRememberedFlag(BAR_HIDDEN_KEY);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const drawer = phone && drawerOpen && !sideOpen;
  const barShown = phone ? drawer : !hidden;
  const sideOver = useSideOver(barShown);
  const { parent } = navigation;

  // Where the page puts its title, its state and actions, and what went wrong with them.
  const [title, setTitle] = useState(null);
  const [acts, setActs] = useState(null);
  const [notice, setNotice] = useState(null);
  const slots = useMemo(() => ({ title, acts, notice, phone }), [title, acts, notice, phone]);

  const barRef = useRef(null);
  const closeRef = useRef(null);
  const menuRef = useRef(null);
  const mainRef = useRef(null);
  const findRef = useRef(null);
  // Where the focus goes once the bar has come or gone: what had it may be gone.
  const focusNext = useRef(null);
  useEffect(() => {
    focusNext.current?.current?.focus();
    focusNext.current = null;
  }, [barShown]);

  // A window made wide, or a side bar opened over it, ends the drawer for good.
  useEffect(() => {
    if (drawerOpen && !drawer) setDrawerOpen(false);
  }, [drawerOpen, drawer]);

  function openBar() {
    focusNext.current = closeRef;
    if (phone) {
      onDrawerOpen?.();
      setDrawerOpen(true);
    } else {
      setHidden(false);
    }
  }

  function closeBar(focus = menuRef) {
    focusNext.current = focus;
    if (phone) setDrawerOpen(false);
    else setHidden(true);
  }

  // What had the focus when a key took it to the search, to give it back.
  const cameFrom = useRef(null);

  function goToFind() {
    const active = document.activeElement;
    cameFrom.current = active && active !== document.body && !drawer ? active : null;
    if (drawer) closeBar(findRef);
    else findRef.current?.focus();
  }

  /** Escape in the empty search: back to where the person was. Says whether it was done. */
  function leaveFind() {
    const from = cameFrom.current?.isConnected ? cameFrom.current : null;
    cameFrom.current = null;
    from?.focus();
    return Boolean(from);
  }

  const goToFindNow = useRef(goToFind);
  goToFindNow.current = goToFind;
  useEffect(() => {
    function onKeyDown(event) {
      if (!asksToFind(event)) return;
      // A dialog, or the side bar's sheet, holds the keyboard while it is open.
      const modal = [...document.querySelectorAll("[aria-modal='true']")].some((element) => element !== barRef.current);
      if (modal) return;
      event.preventDefault();
      goToFindNow.current();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (!drawer) return undefined;
    function onKeyDown(event) {
      // A list open in the drawer takes the first Escape for itself.
      if (event.key !== "Escape" || event.defaultPrevented) return;
      focusNext.current = menuRef;
      setDrawerOpen(false);
    }
    const release = holdPage();
    document.addEventListener("keydown", onKeyDown);
    return () => {
      release();
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [drawer]);

  /** A link of the frame that the application followed; one opened in a new tab changes nothing here. */
  const followed = (event) => event.defaultPrevented && event.target.closest("a");

  function onBarClick(event) {
    if (drawer && followed(event)) closeBar(mainRef);
  }

  function onFindClick(event) {
    // The list it was chosen from is gone: on to the page.
    if (followed(event)) mainRef.current?.focus({ preventScroll: true });
  }

  const asDrawer = drawer
    ? { role: "dialog", "aria-modal": "true", "aria-label": "Menu", onKeyDown: (event) => wrapTab(event, barRef.current) }
    : {};

  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      {barShown ? (
        <div className={drawer ? "bar bar--drawer" : "bar"} ref={barRef} onClick={onBarClick} {...asDrawer}>
          <div className="bar__window">
            <Bar
              navigation={navigation}
              hideRef={closeRef}
              onHide={() => closeBar()}
              drawerHead={
                drawer ? (
                  <div className="bar__head">
                    <button type="button" ref={closeRef} className="strip__menu" aria-label="Close the menu" onClick={() => closeBar()}>
                      <Icon name="menu" />
                    </button>
                    <Link className="bar__home" href={paths.workspace()} aria-label="Foreman">
                      <Logo />
                    </Link>
                    <span className="strip__right">
                      <button type="button" className="strip__menu" aria-label="Search" onClick={goToFind}>
                        <Icon name="search" />
                      </button>
                      {/* The top bar's keeps the ref: this one goes with the drawer. */}
                      {toggle ? cloneElement(toggle, { ref: null }) : null}
                    </span>
                  </div>
                ) : null
              }
            />
          </div>
        </div>
      ) : null}
      <div className="shell__column">
        <header className="strip">
          <div className="strip__words">
          {(phone && !parent) || (!phone && hidden) ? (
            <button
              type="button"
              ref={menuRef}
              className="strip__menu"
              aria-label={phone ? "Open the menu" : "Show the bar"}
              title={phone ? undefined : "Show the bar"}
              aria-haspopup={phone ? "dialog" : undefined}
              aria-expanded={barShown}
              onClick={openBar}
            >
              <Icon name={phone ? "menu" : "panel-left"} />
            </button>
          ) : null}
          <Path parent={parent} phone={phone} />
          <div className="strip__title" ref={setTitle} />
          <div className="strip__acts" ref={setActs} />
          </div>
          <div className="strip__right">
            <div className="strip__find" onClick={onFindClick}>
              <Find projects={navigation.projects} project={navigation.project} fieldRef={findRef} onLeave={leaveFind} phone={phone} />
            </div>
            {toggle}
          </div>
        </header>
        <div className="shell__body">
          <main className={side && sideOpen && !sideOver ? "page page--beside" : "page"} id="main" tabIndex={-1} ref={mainRef}>
            <div className="page-notice" ref={setNotice} />
            <HeadSlots.Provider value={slots}>{children}</HeadSlots.Provider>
          </main>
          {side && sideOpen ? (
            <aside className={sideOver ? "manager-slot manager-slot--over" : "manager-slot"} aria-label={sideLabel} data-open="true">
              <SideOverContext.Provider value={sideOver}>{side}</SideOverContext.Provider>
            </aside>
          ) : null}
        </div>
      </div>
    </div>
  );
}
