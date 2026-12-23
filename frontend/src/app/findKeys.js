// The keys that open the find field: `/`, and Ctrl+K (or Cmd+K).

export const FIND_KEYS = "/ Control+K Meta+K";

// An input that takes no text (a checkbox, a button) loses nothing to a shortcut.
const NOT_TYPED_IN = new Set(["button", "checkbox", "color", "file", "image", "radio", "range", "reset", "submit"]);

/** Whether what has the focus takes keys for itself: a field, a list of choices, an editor or an open menu. */
function takesKeys(element) {
  if (!element?.closest) return false;
  if (element.tagName === "INPUT") return !NOT_TYPED_IN.has(element.type);
  return Boolean(
    element.isContentEditable ||
      element.closest("textarea, select, [contenteditable]:not([contenteditable='false']), [role='textbox'], [role='menu'], [role='listbox']"),
  );
}

/** Whether a key press asks for the find field. One made in a field never does. */
export function asksToFind(event) {
  if (event.defaultPrevented || event.repeat || event.isComposing || event.altKey || takesKeys(event.target)) return false;
  // `/` needs Shift on some keyboards.
  if (event.key === "/") return !event.ctrlKey && !event.metaKey;
  return event.key?.toLowerCase() === "k" && !event.shiftKey && event.ctrlKey !== event.metaKey;
}
