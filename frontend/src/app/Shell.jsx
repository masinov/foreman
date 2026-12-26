import React, { useEffect, useRef, useState } from "react";

import { wrapTab } from "../ui/focus";
import { Icon } from "../ui/Icon";
import { Logo } from "../ui/Logo";
import { Bar, useOpened } from "./Bar";
import { BAR_HIDDEN_KEY, SideOverContext, usePhone, useSideOver } from "./frame";
import { asksToFind } from "./findKeys";
import { Path } from "./Path";
import { paths } from "./paths";
import { useRememberedFlag } from "./remembered";
import { Link } from "./router";

/**
 * The frame every page sits in (docs/design/dashboard-v7/README.md, "The
 * frame"): the bar with the tree on the left, the strip over the page (the
 * path, the work, the side bar's toggle), the page, and the side bar's slot.
 *
 * On a wide screen the bar is a column, and hiding it is remembered in this
 * browser. On a phone it is a drawer over the page, opened from the strip, and
 * nothing about it is remembered. `onDrawerOpen` lets the application put the
 * side bar's sheet away first: the two are never open at once.
 *
 * `/` and Ctrl+K go to the find field at the top of the bar. A bar that is
 * hidden is laid over the page for as long as the person is in it, and what is
 * remembered does not change.
 */
export function Shell({
  route,
  params,
  navigation,
  stripRight = null,
  side = null,
  sideOpen = false,
  sideLabel = "Manager",
  onDrawerOpen,
  children,
}) {
  const phone = usePhone();
  const [hidden, setHidden] = useRememberedFlag(BAR_HIDDEN_KEY);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [opened, toggle] = useOpened();
  const drawer = phone && drawerOpen && !sideOpen;
  const [peek, setPeek] = useState(false);
  const peeking = peek && hidden && !phone;
  const barShown = phone ? drawer : !hidden || peeking;
  // Laid over the page, the bar takes no room of it.
  const sideOver = useSideOver(barShown && !peeking);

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
    setPeek(false);
    if (phone) setDrawerOpen(false);
    else setHidden(true);
  }

  // What had the focus when a key took it to the find field, to give it back.
  const cameFrom = useRef(null);

  function goToFind() {
    const active = document.activeElement;
    cameFrom.current = active && active !== document.body ? active : null;
    if (barShown) {
      findRef.current?.focus();
      return;
    }
    focusNext.current = findRef;
    if (phone) {
      onDrawerOpen?.();
      setDrawerOpen(true);
    } else {
      setPeek(true);
    }
  }

  /** Escape in the empty find field: back to where the person was. Says whether it was done. */
  function leaveFind() {
    // The drawer closes on Escape itself.
    if (drawer) return false;
    const from = cameFrom.current?.isConnected ? cameFrom.current : null;
    cameFrom.current = null;
    if (peeking) {
      focusNext.current = from ? { current: from } : menuRef;
      setPeek(false);
      return true;
    }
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
    if (!peeking) return undefined;
    function onElsewhere(event) {
      if (!barRef.current?.contains(event.target)) setPeek(false);
    }
    document.addEventListener("mousedown", onElsewhere);
    document.addEventListener("focusin", onElsewhere);
    return () => {
      document.removeEventListener("mousedown", onElsewhere);
      document.removeEventListener("focusin", onElsewhere);
    };
  }, [peeking]);

  useEffect(() => {
    if (!drawer) return undefined;
    function onKeyDown(event) {
      // A list open in the drawer takes the first Escape for itself.
      if (event.key !== "Escape" || event.defaultPrevented) return;
      focusNext.current = menuRef;
      setDrawerOpen(false);
    }
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = overflow;
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [drawer]);

  function onBarClick(event) {
    // A choice: a link the application followed. A new tab leaves the drawer.
    if (!event.defaultPrevented || !event.target.closest("a")) return;
    if (drawer) {
      closeBar(mainRef);
    } else if (peeking) {
      focusNext.current = mainRef;
      setPeek(false);
    } else if (event.target.closest(".find")) {
      // The list it was chosen from is gone: on to the page.
      mainRef.current?.focus({ preventScroll: true });
    }
  }

  const barKind = drawer ? "bar bar--drawer" : peeking ? "bar bar--over" : "bar";
  const asDrawer = drawer
    ? { role: "dialog", "aria-modal": "true", "aria-label": "Menu", onKeyDown: (event) => wrapTab(event, barRef.current) }
    : {};

  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      {drawer ? <div className="drawer-backdrop" onClick={() => closeBar()} /> : null}
      {barShown ? (
        <div className={barKind} ref={barRef} onClick={onBarClick} {...asDrawer}>
          <div className="bar__window">
            <Bar
              navigation={navigation}
              opened={opened}
              onToggle={toggle}
              drawer={drawer}
              onClose={() => closeBar()}
              closeRef={closeRef}
              findRef={findRef}
              onLeaveFind={leaveFind}
            />
          </div>
        </div>
      ) : null}
      <div className="shell__column">
        <header className="strip">
          {phone || hidden ? (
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
              <Icon name="panel-left" />
            </button>
          ) : null}
          {phone ? (
            <Link className="strip__home" href={paths.workspace()} aria-label="Foreman">
              <Logo />
            </Link>
          ) : null}
          <Path route={route} params={params} navigation={navigation} />
          <div className="strip__right">{stripRight}</div>
        </header>
        <div className="shell__body">
          <main className="page" id="main" tabIndex={-1} ref={mainRef}>
            {children}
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
