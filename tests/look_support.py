"""What a page is measured by against ``docs/design/look/README.md``, in a real browser.

``measure(page)`` returns what breaks the look on the page that is open, by rule;
a page that follows it has empty lists. The numbers are the README's own: they are
written here and not read from the tokens, so that a token changed by mistake fails.
"""

from __future__ import annotations

import base64
from typing import Any

#: The phone's layout begins here (README, "On a phone").
PHONE = 760

HELPERS = """
const NEEDS = "rgb(30, 35, 41)", BLOCKS = ["rgb(16, 18, 21)", NEEDS];
const near = (a, b, by = 0.6) => Math.abs(a - b) <= by;
const shown = (el) => el.checkVisibility({ visibilityProperty: true }) && el.getClientRects().length > 0 && !el.closest(".visually-hidden");
const says = (el) => (el.getAttribute("aria-label") || el.textContent || el.tagName).trim().replace(/\\s+/g, " ").slice(0, 60);
const words = (el) => { const range = document.createRange(); range.selectNodeContents(el); return range.getBoundingClientRect(); };
const parse = (value) => { const [r, g, b, a = 1] = value.match(/[\\d.]+/g).map(Number); return [r, g, b, a]; };
const over = ([r, g, b, a], [x, y, z]) => [r * a + x * (1 - a), g * a + y * (1 - a), b * a + z * (1 - a)];
const light = (rgb) => { const [r, g, b] = rgb.map((c) => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
const contrast = (a, b) => { const [x, y] = [light(a), light(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
/* The words a title breaks in two although a line has room for each: a hyphen and a slash may end a line. */
const broken = (title, room) => {
    const out = [], texts = document.createTreeWalker(title, NodeFilter.SHOW_TEXT);
    for (let node = texts.nextNode(); node; node = texts.nextNode()) for (const word of shown(node.parentElement) ? node.data.matchAll(/[^\\s\\/\u2010-\u2014-]+/g) : []) {
        const range = document.createRange();
        range.setStart(node, word.index);
        range.setEnd(node, word.index + word[0].length);
        if (new Set([...range.getClientRects()].map((part) => Math.round(part.top))).size < 2) continue;
        /* What stands between two spaces is broken where it is longer than a line: a path, a call. */
        range.setStart(node, node.data.slice(0, word.index).search(/\\S*$/));
        range.setEnd(node, word.index + node.data.slice(word.index).match(/^\\S*/)[0].length);
        if ([...range.getClientRects()].reduce((sum, part) => sum + part.width, 0) < room) out.push(word[0]);
    }
    return out;
};
/* A block is what has a block's border, corners and ground, whatever it is called. */
const isBlock = (el) => { const s = getComputedStyle(el); return BLOCKS.includes(s.backgroundColor) && s.borderRadius === "8px" && s.borderLeftWidth === "1px" && s.borderTopWidth === "1px"; };
const blocks = () => [...document.querySelectorAll("main *")].filter((el) => shown(el) && isBlock(el));
"""

_MEASURE = """(phone) => {
%s
const gap = phone ? 12 : 20, pad = phone ? 14 : 18;
const found = { band: [], gap: [], ground: [], contrast: [], touch: [], sideways: [], cut: [], apart: [] };
const main = document.querySelector("main"), all = blocks();
if (document.documentElement.scrollWidth > innerWidth) found.sideways.push(`${document.documentElement.scrollWidth} in ${innerWidth}`);

/* The band: 45px with its line, the title at 15px and 600, its text 18px from the border. */
const band = (name, el, title, edge) => {
    const box = el.getBoundingClientRect(), style = getComputedStyle(title), lines = Math.round(words(title).height / 20);
    const line = parseFloat(getComputedStyle(el).borderBottomWidth);
    const last = !el.nextElementSibling;
    /* What goes on on a second line makes its band as high as it needs. */
    const tall = lines > 1 || el.scrollWidth > el.clientWidth || new Set([...el.children].filter(shown).map((each) => each.getBoundingClientRect()).map((b) => Math.round((b.top + b.bottom) / 2))).size > 1 || [...el.children].some((each) => each.getBoundingClientRect().height > 44);
    if (tall ? box.height < 45 : !near(box.height, last ? 44 : 45, last ? 1.1 : 0.6)) found.band.push(`${name}: ${box.height}px high`);
    if (style.fontSize !== "15px" || style.fontWeight !== "600") found.band.push(`${name}: ${style.fontSize} ${style.fontWeight}`);
    if (!near(words(title).left - edge, pad)) found.band.push(`${name}: ${words(title).left - edge}px from the border`);
    /* Over a table's names the two are one band, whose line is the names' own. */
    if (line !== 1 && !last && !block_names(el)) found.band.push(`${name}: no line`);
    if (el.scrollWidth > el.clientWidth + 1) found.band.push(`${name}: cut off`);
};
/* A title goes on on a second line before it is cut, and so does what stands under it: nothing has only the one
   line its row began with, but a file's folders, whose name is whole beside them. */
for (const el of document.querySelectorAll("main :not(.file-path__folders)")) {
    if (el.scrollWidth <= el.clientWidth + 1 || !shown(el)) continue;
    const style = getComputedStyle(el);
    if (style.textOverflow === "ellipsis" && style.whiteSpace === "nowrap") found.cut.push(`${el.className}: ${says(el)}`);
}
/* What a row says stands together: the room that is left over is in one place of it, before its last group. */
if (innerWidth >= 1440) for (const table of document.querySelectorAll("main table")) for (const row of table.tBodies[0]?.rows ?? []) {
    const said = [...row.cells].filter((cell) => shown(cell) && cell.textContent.trim() && !cell.matches(".table__below")).map((cell) => [cell, words(cell)]);
    const far = said.slice(1).filter(([, box], at) => box.left - said[at][1].right > 330).map(([cell]) => says(cell));
    if (far.length > 1) found.apart.push(`${says(row)}: ${far.join(" | ")}`);
}
/* A row's ground reaches its block's edge: no column leaves some of the width to nobody. */
for (const table of document.querySelectorAll("main .section > .table-scroll > .table, main .section > .group > .table-scroll > .table")) {
    const row = [...(table.tBodies[0]?.rows ?? [])].find(shown), block = table.closest(".section").getBoundingClientRect();
    if (row && block.right - row.getBoundingClientRect().right > 1.6) found.apart.push(`${says(table)}: its rows end ${block.right - row.getBoundingClientRect().right}px before the block`);
}
/* Every title is whole words, however little room there is beside a note or a button. */
for (const title of document.querySelectorAll("main :is(h1, h2, h3, h4), .dialog :is(h1, h2, h3, h4)")) {
    const [word] = shown(title) ? broken(title, title.parentElement.clientWidth - 2 * pad) : [];
    if (word) found.band.push(`${says(title)}: "${word}" broken in two`);
}
const block_names = (el) => { const names = el.parentElement.querySelector(":scope > .table-scroll thead tr"); return names && shown(names) && near(names.getBoundingClientRect().bottom, el.getBoundingClientRect().bottom, 1.1) && getComputedStyle(names).borderBottomWidth === "1px"; };
const lists = [];
for (const block of all) {
    if (all.some((other) => other !== block && other.contains(block))) found.band.push(`${says(block)}: a block in a block`);
    const edge = block.getBoundingClientRect().left + 1;
    const heading = block.querySelector(":scope > .section-heading"), work = block.querySelector(":scope > .work__band");
    const columns = [...block.querySelectorAll(".board__heading")].filter(shown);
    if (heading) band(says(heading), heading, heading.querySelector(".section-heading__title"), edge);
    else if (work) {
        /* The work's name is larger, and one heading with its goal and its figures. */
        const title = work.querySelector("h2, h3"), style = getComputedStyle(title);
        if (style.fontSize !== "22px" || style.fontWeight !== "600" || !near(words(title).left - edge, pad)) found.band.push(`${says(title)}: ${style.fontSize} ${style.fontWeight} at ${words(title).left - edge}`);
    } else if (columns.length > 0) {
        for (const column of columns) band(says(column), column, column, column.parentElement.getBoundingClientRect().left + parseFloat(getComputedStyle(column.parentElement).borderLeftWidth));
    } else {
        /* The tab's one list. What filters it is its first row, as high as a band and with a line under it; without
           one it begins with its first group, or its columns' names are the band. A phone has no columns. */
        lists.push(says(block));
        const filter = block.querySelector(":scope > .control-line"), grouped = block.querySelector(":scope > .group") !== null;
        const names = filter || grouped ? null : block.querySelector("thead tr");
        if (filter) {
            const { height } = filter.getBoundingClientRect(), first = [...filter.children].find((each) => shown(each) && each.getBoundingClientRect().width > 1);
            if (height < 44.4 || getComputedStyle(filter).borderBottomWidth !== "1px") found.band.push(`${says(block)}: its filter is ${height}px high, or has no line`);
            if (!near(first.getBoundingClientRect().left - edge, pad)) found.band.push(`${says(block)}: its filter is not on the text's edge`);
        } else if (names && shown(names)) {
            if (names.getBoundingClientRect().top - block.getBoundingClientRect().top > 2) found.band.push(`${says(block)}: something over its columns`);
            const first = [...names.cells].find((cell) => shown(cell) && cell.textContent.trim() && !cell.querySelector(".visually-hidden"));
            if (!near(names.getBoundingClientRect().height, 45, 1.1)) found.band.push(`${says(block)}: columns ${names.getBoundingClientRect().height}px high`);
            if (first && !near(words(first).left - edge, pad) && !names.querySelector("input")) found.band.push(`${says(block)}: columns ${words(first).left - edge}px from the border`);
        } else if (!phone && !grouped && !block.querySelector(":scope > .empty")) found.band.push(`${says(block)}: no title and no columns`);
    }
    /* A group of it begins with a band as a block does. */
    for (const each of block.querySelectorAll(":scope > .group > .section-heading")) band(says(each), each, each.querySelector(".section-heading__title"), edge);
}
if (lists.length > 1) found.band.push(`more than one block without a title: ${lists.join(" | ")}`);

/* The distances: to the frame on every side, and from block to block. */
const beside = [...document.querySelectorAll("aside")].filter((el) => shown(el) && !main.contains(el) && el.getBoundingClientRect().left > innerWidth / 2).map((el) => el.getBoundingClientRect().left);
const nav = document.querySelector(".bar"), strip = document.querySelector(".strip");
const from = nav && shown(nav) && !phone ? nav.getBoundingClientRect().right : 0, to = Math.min(document.documentElement.clientWidth, ...beside);
const under = strip ? strip.getBoundingClientRect().bottom : 0;
const boxes = all.map((el) => [says(el), el.getBoundingClientRect()]);
if (boxes.length > 0) {
    /* An empty list is a sentence on the page, on the blocks' left edge; one thing alone is in the page's middle. */
    const alone = main.querySelector(".centred") !== null && !phone;
    const sentences = [...main.querySelectorAll("p")].filter((el) => shown(el) && !all.some((b) => b.contains(el))).map((el) => el.getBoundingClientRect().left);
    const left = Math.min(...boxes.map(([, b]) => b.left), ...sentences) - from, right = to - Math.max(...boxes.map(([, b]) => b.right));
    if (alone ? !near(left, right, 1) || left < gap : !near(left, gap)) found.gap.push(`${left}px to the left bar`);
    if (!alone && !near(right, gap)) found.gap.push(`${right}px to the window's right`);
    const top = Math.min(...boxes.map(([, b]) => b.top)) - under;
    if (top < gap - 0.6) found.gap.push(`${top}px to the top bar`);
    const bottom = Math.max(...boxes.map(([, b]) => b.bottom)), end = main.getBoundingClientRect().bottom;
    if (end - bottom < gap - 0.6) found.gap.push(`${end - bottom}px to the page's end`);
}
const between = [...main.querySelectorAll("*")].filter((el) => shown(el) && !all.some((b) => b.contains(el) || el.contains(b))).map((el) => el.getBoundingClientRect());
for (const [name, a] of boxes) for (const [other, b] of boxes) {
    if (a === b) continue;
    const row = a.top < b.bottom && b.top < a.bottom, column = a.left < b.right && b.left < a.right;
    if (row && column) found.gap.push(`${name} over ${other}`);
    if (row && a.right <= b.left && !boxes.some(([, c]) => c.left >= a.right && c.right <= b.left && c.top < a.bottom && a.top < c.bottom) && !near(b.left - a.right, gap)) found.gap.push(`${b.left - a.right}px between ${name} and ${other}`);
    if (column && a.bottom <= b.top) {
        const nothing = (r) => !(r.top >= a.bottom - 0.6 && r.bottom <= b.top + 0.6 && r.left < Math.min(a.right, b.right) && r.right > Math.max(a.left, b.left));
        const next = !boxes.some(([, c]) => c.top >= a.bottom && c.bottom <= b.top && c.left < Math.min(a.right, b.right) && c.right > Math.max(a.left, b.left));
        const full = a.right - a.left > 0 && next && between.every(nothing);
        if (next && b.top - a.bottom < gap - 0.6) found.gap.push(`${b.top - a.bottom}px between ${name} and ${other}`);
        /* Two columns of a page end where they end: only blocks of one column are held to the exact distance. */
        else if (full && near(a.left, b.left) && near(a.right, b.right) && !near(b.top - a.bottom, gap)) found.gap.push(`${b.top - a.bottom}px between ${name} and ${other}`);
    }
}

/* Only what waits for a person is the lightest. */
const LIGHTEST = light(parse(NEEDS));
for (const el of document.querySelectorAll("main :is(section, div, aside, article, form, table, tr, li)")) {
    const ground = parse(getComputedStyle(el).backgroundColor);
    if (ground[3] === 1 && shown(el) && light(ground) >= LIGHTEST - 1e-9 && !el.closest(".section--needs, [role=menu], [role=dialog], button")) found.ground.push(says(el));
}
for (const el of all) if (getComputedStyle(el).backgroundColor === NEEDS && !/^Needs you/.test(says(el.querySelector(".section-heading") ?? el))) found.ground.push(`as light as Needs you: ${says(el)}`);

/* Every text with what it stands on. What stands on the frame's lines is measured by its pixels (on_the_frame). */
const ground = (el) => {
    const layers = [];
    for (let at = el; at; at = at.parentElement) {
        const style = getComputedStyle(at), colour = parse(style.backgroundColor);
        if (style.backgroundImage.includes("url(")) return null;
        if (colour[3] > 0) layers.push(colour);
        if (colour[3] === 1) break;
    }
    return layers.reverse().reduce((below, layer) => over(layer, below), [0, 0, 0]);
};
const faded = (el) => { let all = 1; for (let at = el; at; at = at.parentElement) all *= Number(getComputedStyle(at).opacity); return all; };
const read = (el, colour, name) => {
    const below = ground(el), opacity = faded(el);
    if (!below || opacity === 0) return;
    const text = parse(colour);
    if (text[3] === 0) return;
    const ratio = contrast(over([text[0], text[1], text[2], text[3] * opacity], below), below);
    if (ratio < 4.5) found.contrast.push(`${name}: ${ratio.toFixed(2)}`);
};
const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
for (let node = texts.nextNode(); node; node = texts.nextNode()) {
    const el = node.parentElement;
    if (node.data.trim() && !el.closest("svg, script, style, option") && shown(el)) read(el, getComputedStyle(el).color, node.data.trim().slice(0, 40));
}
for (const el of document.querySelectorAll("input:not([type=checkbox], [type=radio]), textarea, select")) if (shown(el)) read(el, el.value || el.tagName === "SELECT" ? getComputedStyle(el).color : getComputedStyle(el, "::placeholder").color, `the field ${el.value || el.placeholder || el.name}`);

/* A finger needs 36px: how far up and down from its middle a touch still reaches it. The
   window is as high as the page meanwhile (measure). A link inside a sentence is as high as its line. */
const moved = new Map();
const scrolls = (el) => { const { overflowX, overflowY } = getComputedStyle(el); return (/auto|scroll/.test(overflowY) && el.scrollHeight > el.clientHeight) || (/auto|scroll/.test(overflowX) && el.scrollWidth > el.clientWidth); };
if (phone) for (const el of document.querySelectorAll("a[href], button, input, select, textarea, summary, [role=menuitem], [role=tab]")) {
    if (!shown(el) || el.closest("[inert], .skip-link") || el.disabled) continue;
    const row = el.matches(".row-link, .file-pick") ? el.closest(".table__row--pickable") : null;
    const label = el.closest("label"), target = row ?? label ?? el;
    /* In what scrolls inside itself (a long list of choices, the board) it is touched once it is in sight. */
    let scroller = el.parentElement;
    while (scroller !== document.body && !scrolls(scroller)) scroller = scroller.parentElement;
    if (scroller !== document.body) {
        if (!moved.has(scroller)) moved.set(scroller, [scroller.scrollLeft, scroller.scrollTop]);
        el.scrollIntoView({ block: "center", inline: "center" });
    }
    const [box] = (row ?? el).getClientRects();
    let x = box.left + box.width / 2, middle = box.top + box.height / 2;
    const reached = (y) => { const hit = document.elementFromPoint(x, y); return hit !== null && target.contains(hit); };
    const reach = () => { let up = 0, down = 0; while (up < 40 && reached(middle - up - 1)) up += 1; while (down < 40 && reached(middle + down + 1)) down += 1; return up + down + 1; };
    /* What lies under something that was opened is not touched meanwhile. */
    const under = document.elementFromPoint(x, middle)?.closest("[role=dialog], [role=menu], [role=presentation], .dialog-backdrop, .bar, .manager-slot, .find__list, .switcher__list");
    if (!reached(middle) && under && !under.contains(el)) continue;
    if (!reached(middle)) { if (middle > 0 && middle < innerHeight && x > 0 && x < innerWidth) found.touch.push(`${says(el)}: covered`); continue; }
    let high = reach();
    /* A choice is touched on its words as well as on its box. */
    if (label && el.matches("[type=checkbox], [type=radio]") && words(label).width > box.width + 1) {
        const beside = document.createRange();
        beside.selectNodeContents(label);
        beside.setStartAfter(el);
        const said = [...beside.getClientRects()].find((each) => each.width > 1) ?? box;
        x = said.left + Math.min(said.width / 2, 20);
        high = Math.min(high, reach());
    }
    /* A name on two lines is two boxes, one under the other: it is as high as they are together. */
    for (const part of row ? [] : [...el.getClientRects()].slice(1)) {
        [x, middle] = [part.left + part.width / 2, part.top + part.height / 2];
        if (reached(middle)) high = Math.max(high, reach());
    }
    const inText = getComputedStyle(el).display === "inline" && [...el.parentElement.childNodes].some((node) => node.nodeType === 3 && node.data.trim());
    if (high < 35 && !inText) found.touch.push(`${el.tagName.toLowerCase()}.${el.className} ${says(label ?? el)}: ${high}px`);
}
for (const [el, [left, top]] of moved) el.scrollTo({ left, top, behavior: "instant" });
return { ...found, blocks: all.length };
}""" % HELPERS

_HIDE = "*, *::before, *::after { color: transparent !important; caret-color: transparent !important; } svg, img { visibility: hidden !important; }"

_FRAME_TEXTS = """(places) => {
%s
const found = [];
for (const place of document.querySelectorAll(places)) {
    const texts = document.createTreeWalker(place, NodeFilter.SHOW_TEXT);
    for (let node = texts.nextNode(); node; node = texts.nextNode()) {
        if (!node.data.trim() || !shown(node.parentElement)) continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        const box = range.getBoundingClientRect(), colour = parse(getComputedStyle(node.parentElement).color);
        if (box.bottom > 0 && box.top < innerHeight) found.push({ text: node.data.trim().slice(0, 40), colour, box: [box.left, box.top, box.right, box.bottom] });
    }
}
return found;
}""" % HELPERS

_WORST = """async ([picture, texts]) => {
%s
const image = new Image();
image.src = `data:image/png;base64,${picture}`;
await image.decode();
const canvas = document.createElement("canvas");
[canvas.width, canvas.height] = [image.width, image.height];
const drawing = canvas.getContext("2d", { willReadFrequently: true });
drawing.drawImage(image, 0, 0);
return texts.map(({ text, colour, box: [left, top, right, bottom] }) => {
    const x = Math.max(0, Math.floor(left)), y = Math.max(0, Math.floor(top));
    const { data } = drawing.getImageData(x, y, Math.max(1, Math.ceil(right) - x), Math.max(1, Math.ceil(bottom) - y));
    let worst = 99, lightest = 0;
    for (let at = 0; at < data.length; at += 4) {
        const below = [data[at], data[at + 1], data[at + 2]];
        worst = Math.min(worst, contrast(over(colour, below), below));
        lightest = Math.max(lightest, light(below));
    }
    return { text, worst, lightest };
});
}""" % HELPERS


#: What fades or slides in has done so.
_STILL = """() => Promise.allSettled(document.getAnimations()
    .filter((each) => each.effect.getTiming().iterations !== Infinity).map((each) => each.finished)).then(() => null)"""


def measure(page: Any) -> dict[str, Any]:
    """What breaks the look on the open page, by rule, and how many blocks it has."""

    page.evaluate(_STILL)
    size = page.viewport_size
    phone = size["width"] <= PHONE
    if phone:
        page.set_viewport_size({**size, "height": page.evaluate("document.documentElement.scrollHeight")})
    try:
        return page.evaluate(_MEASURE, phone)
    finally:
        page.set_viewport_size(size)


def on_the_frame(page: Any, places: str) -> list[dict[str, Any]]:
    """Each text in ``places`` with its contrast to the lightest pixel behind it, and that pixel's luminance.

    The page is pictured without its texts, so what is read is the ground as it is
    drawn: the pattern, what dims it and what a pointed or selected entry adds.
    """

    texts = page.evaluate(_FRAME_TEXTS, places)
    hidden = page.add_style_tag(content=_HIDE)
    picture = page.screenshot(animations="disabled")
    hidden.evaluate("(style) => style.remove()")
    return page.evaluate(_WORST, [base64.b64encode(picture).decode(), texts])


def frame_picture(page: Any) -> list[bytes]:
    """The top bar and the left bar as they are drawn, each a picture."""

    clips = page.evaluate("""() => [".strip", ".bar__window"].map((name) => {
        const { x, y, width, height } = document.querySelector(name).getBoundingClientRect();
        return { x, y, width: Math.min(width, innerWidth - x), height: Math.min(height, innerHeight - y) };
    })""")
    return [page.screenshot(clip=clip, animations="disabled") for clip in clips]


#: The pattern alone: no text, no ground that dims it, and not the frame's own lines.
_PATTERN = """.strip > *, .bar__window > * { visibility: hidden !important; }
.strip *, .bar *, .bar__window *::after, .bar__window *::before, .strip *::before, .strip *::after { visibility: hidden !important; }
.strip, .bar, .bar__window { border-color: rgb(9, 13, 18) !important; visibility: visible !important; }"""

_SEAMS = """async ([picture, bar, top, tile, up]) => {
const image = new Image();
image.src = `data:image/png;base64,${picture}`;
await image.decode();
const canvas = document.createElement("canvas"), wide = image.width, high = image.height;
[canvas.width, canvas.height] = [wide, high];
const drawing = canvas.getContext("2d", { willReadFrequently: true });
drawing.drawImage(image, 0, 0);
/* Where the lines cross one column or one row of pixels: from where to where each is. */
const lines = (x, y, width, height) => {
    const { data } = drawing.getImageData(x, y, width, height), found = [];
    for (let at = 0; at < data.length / 4; at += 1) {
        if (data[4 * at + 2] < 32) continue;
        if (found.length > 0 && found.at(-1)[1] === at - 1) found.at(-1)[1] = at;
        else found.push([at, at]);
    }
    return found;
};
/* A line crosses a seam squarely, so its middle is at the same place on both sides. Under the wordmark it is on
   its bend, and is only held to touch itself. */
const middles = ([from, to], [start, end]) => Math.abs(from + to - start - end) <= 2;
const touch = ([from, to], [start, end]) => start <= to + 1 && end >= from - 1;
const seam = (name, one, other, same = middles) => ({
    name, lines: Math.min(one.length, other.length),
    whole: one.every((each) => other.some((next) => same(each, next))) && other.every((each) => one.some((next) => same(each, next))),
});
/* Beside the frame's own line, 1px, and then wherever one tile ends and the next begins. */
const found = [seam("the corner", lines(bar - 2, 0, 1, top - 1), lines(bar, 0, 1, top - 1)), seam("under the wordmark", lines(0, top - 2, bar - 1, 1), lines(0, top, bar - 1, 1), touch)];
for (let x = bar + tile; x < wide; x += tile) found.push(seam(`the top bar at ${x}`, lines(x - 1, 0, 1, top - 1), lines(x, 0, 1, top - 1)));
for (let y = up + tile; y < high; y += tile) if (y > 0) found.push(seam(`the left bar at ${y}`, lines(0, y - 1, bar - 1, 1), lines(0, y, bar - 1, 1)));
return found;
}"""


def seams(page: Any) -> list[dict[str, Any]]:
    """Every place where the pattern could break, with how many lines cross it and whether each goes on over it.

    The two tiles are 232px and begin 88px over the window (``docs/design/look/blocks.css``).
    """

    alone = page.add_style_tag(content=_PATTERN)
    picture = page.screenshot(animations="disabled")
    alone.evaluate("(style) => style.remove()")
    size = page.evaluate("""() => { const { left, bottom } = document.querySelector(".strip").getBoundingClientRect(); return [left, bottom]; }""")
    return page.evaluate(_SEAMS, [base64.b64encode(picture).decode(), *size, 232, -88])


def lightest(page: Any, words: str) -> dict[str, Any]:
    """The blue (0 to 255) of the lightest pixel in each corner of the window, and behind ``words``."""

    hidden = page.add_style_tag(content=_HIDE)
    picture = page.screenshot(animations="disabled")
    hidden.evaluate("(style) => style.remove()")
    box = page.locator(words).bounding_box()
    return page.evaluate("""async ([picture, box]) => {
        const image = new Image();
        image.src = `data:image/png;base64,${picture}`;
        await image.decode();
        const canvas = document.createElement("canvas");
        [canvas.width, canvas.height] = [image.width, image.height];
        const drawing = canvas.getContext("2d", { willReadFrequently: true });
        drawing.drawImage(image, 0, 0);
        const most = (x, y, width, height) => {
            const { data } = drawing.getImageData(x, y, width, height);
            let found = 0;
            for (let at = 2; at < data.length; at += 4) found = Math.max(found, data[at]);
            return found;
        };
        const size = Math.min(232, image.width / 2);
        return {
            corners: [[0, 0], [image.width - size, 0], [0, image.height - size], [image.width - size, image.height - size]].map(([x, y]) => most(x, y, size, size)),
            behind: most(box.x, box.y, box.width, box.height),
        };
    }""", [base64.b64encode(picture).decode(), box])
