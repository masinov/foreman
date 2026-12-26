import { createContext, useContext, useEffect, useState } from "react";

// How the frame sits in the window: whether the bar on the left is part of
// the page or a drawer over it, whether the person has hidden it, and whether
// the side bar on the right sits beside the page or covers it.

/** Up to this width the bar is a drawer (shell.css repeats it; tokens.css records it). */
export const PHONE_QUERY = "(max-width: 760px)";

/** Where "the bar is hidden" is remembered, per browser (navigation question 6). */
export const BAR_HIDDEN_KEY = "foreman.dashboard.bar.hidden";

function matches(query) {
  try {
    return Boolean(globalThis.matchMedia?.(query).matches);
  } catch {
    return false;
  }
}

/** Whether a media query holds, kept current as the window changes. */
export function useMedia(query) {
  const [holds, setHolds] = useState(() => matches(query));
  useEffect(() => {
    const list = globalThis.matchMedia?.(query);
    if (!list?.addEventListener) return undefined;
    const update = () => setHolds(list.matches);
    update();
    list.addEventListener("change", update);
    return () => list.removeEventListener("change", update);
  }, [query]);
  return holds;
}

/** Up to this width a list's row is two lines (ui.css repeats it; tokens.css records it). */
export const NARROW_QUERY = "(max-width: 640px)";

export function useNarrow() {
  return useMedia(NARROW_QUERY);
}

export function usePhone() {
  return useMedia(PHONE_QUERY);
}

/**
 * Up to this width the side bar covers the page instead of sitting beside it.
 * While the bar on the left is shown it takes its own width of the window, so
 * the side bar covers the page up to that much more (tokens.css records both).
 */
export const OVERLAY_QUERY = "(max-width: 960px)";
export const OVERLAY_WITH_BAR_QUERY = "(max-width: 1208px)";

/** Whether the side bar covers the page, given whether the bar on the left is shown. */
export function useSideOver(barShown) {
  const narrow = useMedia(OVERLAY_QUERY);
  const narrowWithBar = useMedia(OVERLAY_WITH_BAR_QUERY);
  return narrow || (barShown && narrowWithBar);
}

/** What the frame decided, for the panel in the side bar: covering the page, it is a dialog. */
export const SideOverContext = createContext(false);

export function useOverlay() {
  return useContext(SideOverContext);
}
