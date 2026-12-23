import { useEffect, useState } from "react";

// How the frame sits in the window: whether the bar on the left is part of
// the page or a drawer over it, and whether the person has hidden it.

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

export function usePhone() {
  return useMedia(PHONE_QUERY);
}
