import React from "react";

import { useOverlay } from "../../app/frame";
import { Button } from "../../ui/Button";

/**
 * The head of the side bar on the right, a band like the page's beside it: who it is with
 * (`title`), about what (`about`), how that stands (`children`), and at its
 * end what else may be done (`menu`) and the way out.
 */
export function PanelHead({ title, titleId, about = null, menu = null, onClose, children = null }) {
  const overlay = useOverlay();
  return (
    <div className="manager__head">
      <h2 className="manager__title" id={titleId}>
        {title}
      </h2>
      <div className="manager__about">
        {about ? <span className="manager__project">{about}</span> : null}
        {children}
      </div>
      <div className="manager__controls">
        {menu}
        {/* Beside the page it is folded away with the top bar's own sign; over the page it is closed. */}
        <Button small={!overlay} variant="ghost" iconOnly icon={overlay ? "close" : "panel"} className="manager__close" aria-label="Close" title="Close" onClick={onClose} />
      </div>
    </div>
  );
}
