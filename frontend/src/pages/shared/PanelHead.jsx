import React from "react";

import { Button } from "../../ui/Button";

/**
 * The head of the side bar on the right, as tall as the strip: who it is with
 * (`title`), about what (`about`), how that stands (`children`), and at its
 * end what else may be done (`menu`) and the way out.
 */
export function PanelHead({ title, titleId, about = null, menu = null, onClose, children = null }) {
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
        <Button variant="ghost" iconOnly icon="close" className="manager__close" aria-label="Close" title="Close" onClick={onClose} />
      </div>
    </div>
  );
}
