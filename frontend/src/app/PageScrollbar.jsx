import React, { useEffect, useRef } from "react";

const LEAST_THUMB = 32;

/**
 * The page's scrollbar, drawn over the page's right edge. The browser's own
 * takes a strip of the window for itself, and every line of the page would stop
 * before it (docs/design/look/README.md: the lines run to the page's edge). So
 * the browser's is hidden for the page alone (base.css) and this shows where
 * the page is and can be dragged; wheel, keys and touch scroll as ever. It says
 * nothing to assistive technology, as the browser's own does not.
 */
export function PageScrollbar() {
  const track = useRef(null);
  const thumb = useRef(null);

  useEffect(() => {
    const bar = track.current;
    const handle = thumb.current;
    const page = document.documentElement;
    let drag = null;

    function measure() {
      const room = bar.clientHeight;
      const beyond = page.scrollHeight - page.clientHeight;
      const length = Math.min(room, Math.max(LEAST_THUMB, (room * page.clientHeight) / (page.scrollHeight || 1)));
      return { beyond, length, travel: room - length };
    }

    function draw() {
      const { beyond, length, travel } = measure();
      bar.classList.toggle("page-scrollbar--needed", beyond > 1);
      bar.style.setProperty("--thumb-length", `${length}px`);
      bar.style.setProperty("--thumb-top", `${beyond > 0 ? (travel * window.scrollY) / beyond : 0}px`);
    }

    function onDown(event) {
      if (event.button !== 0) return;
      // The text of the page is not selected by the drag.
      event.preventDefault();
      handle.setPointerCapture(event.pointerId);
      drag = { from: event.clientY, scrolled: window.scrollY };
    }

    function onMove(event) {
      if (!drag) return;
      const { beyond, travel } = measure();
      if (travel > 0) window.scrollTo(0, drag.scrolled + ((event.clientY - drag.from) * beyond) / travel);
    }

    function onUp() {
      drag = null;
    }

    draw();
    window.addEventListener("scroll", draw, { passive: true });
    window.addEventListener("resize", draw);
    handle.addEventListener("pointerdown", onDown);
    handle.addEventListener("pointermove", onMove);
    handle.addEventListener("lostpointercapture", onUp);
    // The page grows and shrinks as it loads and as things open in it.
    const observer = window.ResizeObserver ? new ResizeObserver(draw) : null;
    observer?.observe(document.body);
    return () => {
      window.removeEventListener("scroll", draw);
      window.removeEventListener("resize", draw);
      handle.removeEventListener("pointerdown", onDown);
      handle.removeEventListener("pointermove", onMove);
      handle.removeEventListener("lostpointercapture", onUp);
      observer?.disconnect();
    };
  }, []);

  return (
    <div className="page-scrollbar" ref={track} aria-hidden="true">
      <div className="page-scrollbar__thumb" ref={thumb} />
    </div>
  );
}
