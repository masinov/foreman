import React, { useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";

import { FOCUSABLE, wrapTab } from "./focus";
import { Icon } from "./Icon";

// Shared across all mounted dialogs so closing stacked dialogs in one render
// (e.g. a form dialog and its confirmation) always restores body scrolling.
let openDialogCount = 0;
let savedBodyOverflow = "";
const openDialogStack = [];

function focusPanel(panel) {
  if (!panel) return;
  const body = panel.querySelector(".dialog__body");
  const foot = panel.querySelector(".dialog__footer");
  const first =
    panel.querySelector("[data-autofocus]:not(:disabled)") ||
    body?.querySelector(FOCUSABLE) ||
    foot?.querySelector(FOCUSABLE) ||
    panel.querySelector(FOCUSABLE) ||
    panel;
  first.focus();
}

/**
 * A modal dialog. It is labelled by its title, keeps keyboard focus inside
 * itself while open (Tab and Shift+Tab wrap), closes on Escape, backdrop click,
 * or its header close button when `dismissible` and not `busy`, locks
 * background scrolling, and gives focus back to what had it when it opened.
 *
 * Focus starts on the first element marked `data-autofocus`, else on the
 * first focusable element inside the body or footer. `footer` holds the actions.
 */
export function Dialog({
  open,
  title,
  description,
  onClose,
  footer,
  children,
  className = "",
  dismissible = true,
  busy = false,
}) {
  const titleId = useId();
  const descriptionId = useId();
  const panelRef = useRef(null);
  const backdropTargetRef = useRef(null);
  const onCloseRef = useRef(onClose);
  const canDismiss = dismissible && !busy;
  const canDismissRef = useRef(canDismiss);
  onCloseRef.current = onClose;
  canDismissRef.current = canDismiss;

  useEffect(() => {
    if (!open) return undefined;
    const previous = document.activeElement;
    if (openDialogCount === 0) {
      savedBodyOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";
    }
    openDialogCount += 1;
    const entry = Symbol("dialog");
    openDialogStack.push(entry);

    focusPanel(panelRef.current);

    function handleDocumentKeyDown(event) {
      if (event.key !== "Escape") return;
      if (openDialogStack[openDialogStack.length - 1] !== entry) return;
      event.stopPropagation();
      if (canDismissRef.current) onCloseRef.current?.();
    }
    document.addEventListener("keydown", handleDocumentKeyDown);

    return () => {
      document.removeEventListener("keydown", handleDocumentKeyDown);
      const idx = openDialogStack.lastIndexOf(entry);
      if (idx >= 0) openDialogStack.splice(idx, 1);
      openDialogCount = Math.max(0, openDialogCount - 1);
      if (openDialogCount === 0) {
        document.body.style.overflow = savedBodyOverflow;
      }
      if (previous && typeof previous.focus === "function" && document.contains(previous)) previous.focus();
    };
  }, [open]);

  // If a submit button was disabled while busy and focus dropped to document.body,
  // put focus back inside the dialog once the request finishes.
  useEffect(() => {
    if (!open || busy) return;
    const panel = panelRef.current;
    if (panel && !panel.contains(document.activeElement)) {
      focusPanel(panel);
    }
  }, [open, busy]);

  if (!open) return null;

  function handleKeyDown(event) {
    wrapTab(event, panelRef.current);
  }

  function handleBackdropMouseDown(event) {
    backdropTargetRef.current = event.target;
  }

  function handleBackdropClick(event) {
    if (!canDismissRef.current) return;
    if (event.target === event.currentTarget && backdropTargetRef.current === event.currentTarget) {
      onCloseRef.current?.();
    }
  }

  return createPortal(
    <div
      className="dialog-backdrop"
      onMouseDown={handleBackdropMouseDown}
      onClick={handleBackdropClick}
    >
      <div
        ref={panelRef}
        className={["dialog", className].filter(Boolean).join(" ")}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        tabIndex={-1}
        onKeyDown={handleKeyDown}
      >
        <div className="dialog__head">
          <h2 className="dialog__title" id={titleId}>
            {title}
          </h2>
          {dismissible && onClose ? (
            <button
              type="button"
              className="dialog__close"
              aria-label="Close"
              disabled={busy}
              onClick={() => canDismiss && onClose()}
            >
              <Icon name="close" />
            </button>
          ) : null}
        </div>
        {description ? (
          <p className="dialog__description" id={descriptionId}>
            {description}
          </p>
        ) : null}
        <div className="dialog__body">{children}</div>
        {footer ? <div className="dialog__footer">{footer}</div> : null}
      </div>
    </div>,
    document.body,
  );
}
