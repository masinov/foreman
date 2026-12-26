// The page stays where it is while something over it has the person: a dialog,
// the drawer. Its scrollbar goes, and the page keeps the room it had, so that
// nothing under the dialog moves sideways.

let holds = 0;
let before = null;

/** Keep the page from scrolling until the answer is called. Held more than once, it waits for the last. */
export function holdPage() {
  const root = document.documentElement;
  if (holds === 0) {
    before = { overflow: document.body.style.overflow, gutter: root.style.scrollbarGutter ?? "" };
    if (window.innerWidth > root.clientWidth) root.style.scrollbarGutter = "stable";
    document.body.style.overflow = "hidden";
  }
  holds += 1;
  let held = true;
  return () => {
    if (!held) return;
    held = false;
    holds -= 1;
    if (holds > 0) return;
    document.body.style.overflow = before.overflow;
    root.style.scrollbarGutter = before.gutter;
  };
}
