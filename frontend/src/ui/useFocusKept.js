import { useLayoutEffect, useRef } from "react";

/** The key of the row an element is in: what the nearest row around it marks with `data-place`. */
function placeOf(element, root) {
  for (let at = element; at && at !== root; at = at.parentElement) {
    if (at.dataset.placeOf) return at.dataset.placeOf;
    if (at.dataset.place) return at.dataset.place;
    const mark = at.matches("tr, li") ? at.querySelector("[data-place]") : null;
    if (mark) return mark.dataset.place;
  }
  return null;
}

/**
 * Keep the keyboard's place in a list that changes under the person: a task's
 * link goes when the task gives a resource back, a note when it is discarded.
 * What had the focus and is gone gives it to its row's own mark (`data-place`,
 * on something that can take the focus), or to the list when the row is gone.
 *
 * Returns the ref of the list's container, which needs `tabIndex={-1}`. What
 * is inside a row but not in its `tr` or `li` says whose it is with
 * `data-place-of`.
 */
export function useFocusKept() {
  const root = useRef(null);
  // Read while rendering on purpose: once React has removed the element, the
  // document no longer says which one had the focus (as app/Tree.jsx).
  const active = document.activeElement;
  const held = root.current && active !== root.current && root.current.contains(active) ? { place: placeOf(active, root.current) } : null;

  useLayoutEffect(() => {
    if (!held || !root.current) return;
    if (document.activeElement && document.activeElement !== document.body) return;
    const marks = [...root.current.querySelectorAll("[data-place]")];
    (marks.find((mark) => mark.dataset.place === held.place) ?? root.current).focus();
  });

  return root;
}
