"""The one wait of the browser tests: until the open page is drawn as a person sees it.

``drawn(page)`` comes before anything of a page is measured: a size, a place, a colour, a picture. A page's load event
comes before the dashboard has asked its server for anything, and before the pattern's files are asked for, so a test
that measures after ``goto`` measures whatever a slow machine had done by then (FOR-417). It comes again after whatever
changes the page: a press, another width, a style that a test adds. ``measure`` and the others of ``look_support``, and
``divided`` of ``one_box_support``, wait by themselves; a test that measures on its own calls it.
``tests/test_drawn_support.py`` fails on one that does not.
"""

from __future__ import annotations

import time
from typing import Any
from weakref import WeakKeyDictionary


class _Asked:
    """What the page that is open in a context asked for: how often, what has no answer yet, and what came.

    Playwright says so of every file. The page's own list of what it read (``performance``) leaves out some of them.
    """

    def __init__(self) -> None:
        self.times = 0
        self._another_page()

    def _another_page(self) -> None:
        self.open: set[Any] = set()
        self.came: set[str] = set()
        self.refused: set[str] = set()
        self.answers = 0

    def begin(self, request: Any) -> None:
        # A page's stream of events stays open for as long as the page.
        if request.resource_type == "eventsource":
            return
        if request.is_navigation_request():
            self._another_page()
        self.times += 1
        self.open.add(request)

    def answer(self, response: Any) -> None:
        (self.came if response.status < 400 else self.refused).add(response.url)

    def end(self, request: Any) -> None:
        self.open.discard(request)
        self.answers += request.resource_type == "fetch"

    def fail(self, request: Any) -> None:
        self.end(request)
        self.refused.add(request.url)


_ASKED: WeakKeyDictionary[Any, _Asked] = WeakKeyDictionary()


def follow(context: Any) -> None:
    """Keep count of what the page of ``context`` asks for. Before it is opened."""

    asked = _ASKED[context] = _Asked()
    # Playwright 1.65 takes a function or a method written in Python, and no method of a set (``open.discard``).
    context.on("request", asked.begin)
    context.on("response", asked.answer)
    context.on("requestfinished", asked.end)
    context.on("requestfailed", asked.fail)


#: Two frames of the page, and then: whether anything changed meanwhile, what is not there yet, what never will be, and
#: the pictures it stands on (the pattern).
_TWO_FRAMES = """async () => {
const frame = () => new Promise(requestAnimationFrame);
let changed = document.fonts.status === "loading";
const watch = new MutationObserver(() => { changed = true; });
watch.observe(document, { subtree: true, childList: true, characterData: true, attributes: true });
await frame();
await frame();
changed ||= watch.takeRecords().length > 0;
watch.disconnect();
const waits = new Set(), lost = new Set(), pictures = new Set();
if (document.querySelector("main [aria-busy=true]")) waits.add("the rows of a list");
/* The faces of the text that is on the page: the others are not asked for. */
for (const face of document.fonts) {
    const name = `the face ${face.family.replaceAll('"', "")} ${face.weight}`;
    if (face.status === "loading") waits.add(name);
    if (face.status === "error") lost.add(name);
}
for (const el of document.querySelectorAll("body, body *")) {
    const image = getComputedStyle(el).backgroundImage;
    if (image.includes("url(") && el.getClientRects().length > 0) for (const [, address] of image.matchAll(/url\\("(?!data:)([^"]+)"\\)/g)) pictures.add(address);
}
/* What fades or slides in has done so. */
for (const each of document.getAnimations()) {
    if (each.playState === "running" && each.effect?.getTiming().iterations !== Infinity) waits.add(`the end of ${each.animationName ?? `a change of ${each.transitionProperty}`}`);
}
return { changed, waits: [...waits], lost: [...lost], pictures: [...pictures] };
}"""


def drawn(page: Any, seconds: float = 15.0) -> None:
    """Wait until ``page`` is drawn: its answers in, its text in its own faces, its pattern there, and nothing moving.

    It is drawn once two frames in a row change nothing and nothing is still asked for. One that is not drawn after
    ``seconds`` fails with what it waits for, and one whose face or picture was refused fails at once: what is
    measured then is another page.
    """

    asked = _ASKED.get(page.context)
    assert asked is not None, "drawn_support.follow(context) comes before the page of a context is opened"
    end = time.monotonic() + seconds
    while True:
        times, waited = asked.times, bool(asked.open)
        seen = page.evaluate(_TWO_FRAMES)
        missing = [each for each in seen["pictures"] if each not in asked.came]
        lost = [*seen["lost"], *(f"the picture {each}" for each in missing if each in asked.refused)]
        assert not lost, f"{page.url} is drawn without {', '.join(lost)}: it could not be read"
        waits = [*seen["waits"], *(f"the picture {each}" for each in missing), *(f"an answer from {each.url}" for each in asked.open)]
        if not asked.answers:
            waits.append("the first answer of the server")
        if not (waits or waited or seen["changed"] or asked.times != times):
            return
        assert time.monotonic() < end, f"{page.url} is not drawn after {seconds:g} s: it waits for {', '.join(waits) or 'an end of its changes'}"
