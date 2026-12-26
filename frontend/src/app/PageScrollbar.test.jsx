import { act, fireEvent, render } from "@testing-library/react";

import { PageScrollbar } from "./PageScrollbar";

/** A window `height` high over a page `length` long, scrolled to `top`. */
function stubPage({ height, length, top = 0 }) {
  vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(height);
  vi.spyOn(document.documentElement, "scrollHeight", "get").mockReturnValue(length);
  vi.spyOn(HTMLDivElement.prototype, "clientHeight", "get").mockReturnValue(height);
  vi.stubGlobal("scrollY", top);
  vi.stubGlobal("scrollTo", vi.fn());
}

const drawn = (container) => {
  const bar = container.querySelector(".page-scrollbar");
  return {
    needed: bar.classList.contains("page-scrollbar--needed"),
    length: bar.style.getPropertyValue("--thumb-length"),
    top: bar.style.getPropertyValue("--thumb-top"),
  };
};

/** jsdom has no PointerEvent: a mouse event with the pointer's name. */
const pointer = (node, type, init) => act(() => void node.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, ...init })));

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("the page's scrollbar", () => {
  it("shows how much of the page is seen and where, and follows the scroll", () => {
    stubPage({ height: 500, length: 2000 });
    const { container } = render(<PageScrollbar />);
    expect(drawn(container)).toEqual({ needed: true, length: "125px", top: "0px" });
    vi.stubGlobal("scrollY", 1500);
    fireEvent.scroll(window);
    // The end of the page: the thumb is at the end of its track.
    expect(drawn(container).top).toBe("375px");
    expect(container.firstChild).toHaveAttribute("aria-hidden", "true");
  });

  it("is not there on a page that fits", () => {
    stubPage({ height: 500, length: 500 });
    const { container } = render(<PageScrollbar />);
    expect(drawn(container).needed).toBe(false);
  });

  it("scrolls the page when its thumb is dragged, and stops when it is let go", () => {
    stubPage({ height: 500, length: 2000, top: 300 });
    const { container } = render(<PageScrollbar />);
    const thumb = container.querySelector(".page-scrollbar__thumb");
    thumb.setPointerCapture = vi.fn();
    pointer(thumb, "pointerdown", { button: 0, clientY: 100 });
    pointer(thumb, "pointermove", { clientY: 175 });
    // 75 of the 375 the thumb can move is a fifth of the 1500 the page can.
    expect(window.scrollTo).toHaveBeenLastCalledWith(0, 600);
    pointer(thumb, "lostpointercapture", {});
    pointer(thumb, "pointermove", { clientY: 300 });
    expect(window.scrollTo).toHaveBeenCalledTimes(1);
  });
});
