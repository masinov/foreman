import React, { useId, useLayoutEffect, useRef, useState } from "react";

import { Caret } from "./Caret";

const FOLDED = "long-text__text--folded";
// Folded to more lines than this it may show two more rather than fold, and one more below that.
const MANY_LINES = 8;

/**
 * Text as it was written, line breaks kept. Text longer than a dozen lines
 * (four with `short`, where a page wants less of it at first) is folded to that
 * height with a "Show all" under it, so a long text does not push the rest
 * of the page out of reach. Short text gets no control, nor does one with only a
 * line or two more than that, which takes less room than the control and the fold.
 *
 * With `brief` it folds to its first three lines (a command an agent ran).
 * With `output` it is what a program printed (a tool's result, test output,
 * an error): monospace, quieter, and folded to its first three lines, with
 * the same "Show all" when there is more.
 *
 * `lines` folds it to that many instead, where a page wants its own number.
 *
 * The control must not read as one more line of the text above it: it has
 * the look of everything that opens more in place (`expander` in ui.css),
 * with a caret that points down while there is more to show and up once it
 * is all shown.
 */
export function LongText({ children, className = "", short = false, brief = false, output = false, lines = null }) {
  // Output is preformatted; anything else may hold formatted blocks (lists, paragraphs).
  const Tag = output ? "pre" : "div";
  const ref = useRef(null);
  const id = useId();
  const [open, setOpen] = useState(false);
  const [folds, setFolds] = useState(false);

  // Whether it folds is a fact about the rendered text at this width: measure
  // it while folded, and again when the window changes size.
  useLayoutEffect(() => {
    // A page may say how many lines fit where the text is (`lines`); the
    // number reaches the stylesheet as the fold's custom property.
    const el = ref.current;
    if (el) {
      if (lines) el.style.setProperty("--long-text-lines", String(lines));
      else el.style.removeProperty("--long-text-lines");
    }
    if (open) return undefined;
    const measure = () => {
      const node = ref.current;
      if (!node) return;
      node.classList.add(FOLDED);
      const hidden = node.scrollHeight - node.clientHeight;
      const line = parseFloat(getComputedStyle(node).lineHeight) || 0;
      const spare = node.clientHeight > MANY_LINES * line ? 2 : 1;
      const cut = hidden > 1 + spare * line;
      node.classList.toggle(FOLDED, cut);
      setFolds(cut);
    };
    measure();
    window.addEventListener("resize", measure);
    const observer = typeof ResizeObserver !== "undefined" && el ? new ResizeObserver(measure) : null;
    if (observer && el) observer.observe(el);
    return () => {
      window.removeEventListener("resize", measure);
      observer?.disconnect();
    };
  }, [children, open, short, brief, output, lines]);

  return (
    <div className="long-text">
      <Tag
        ref={ref}
        id={id}
        className={[
          "long-text__text",
          output ? "long-text__text--output" : "",
          folds && !open ? FOLDED : "",
          short ? "long-text__text--short" : "",
          brief ? "long-text__text--brief" : "",
          className,
        ].filter(Boolean).join(" ")}
      >
        {children}
      </Tag>
      {folds ? (
        <button
          type="button"
          className="long-text__toggle expander"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
        >
          <Caret direction={open ? "up" : "down"} />
          {open ? "Show less" : "Show all"}
        </button>
      ) : null}
    </div>
  );
}
