import React from "react";

import { Icon } from "./Icon";

/**
 * The small angle on a control that opens more in place. It points `right` on
 * a closed line whose content opens under it, `down` where there is more to
 * show below, and `up` where what is shown can be folded again. Sideways, on
 * a board column: `left` folds it, `right` opens it again. It takes the
 * colour of the control's words.
 */
export function Caret({ direction = "down" }) {
  return <Icon name={`chevron-${direction}`} className={`caret caret--${direction}`} />;
}
