"""How a page is divided, measured against "One thing, one box" (``docs/design/look/README.md``) in a real browser.

``faults(page)`` says what breaks it on the page that is open: a line for each fault, with its
rule and the block it is about. ``routes()`` reads the dashboard's own route table, so a new route is opened
without being added here, and one whose address needs something unknown fails. ``fill`` and ``bare``
make the records of two databases: one that gives every page something to show, and one that gives none anything.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from foreman.domain.findings import Finding
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.domain.notes import Note
from foreman.domain.resources import MakingTask, Resource
from foreman.domain.transitions import Transition
from foreman.domain.workers import Worker
from foreman.mutations import people, resources
from foreman.store import ForemanStore
from look_support import HELPERS

_TABLE = Path(__file__).parents[1] / "frontend/src/app/routes.js"

#: What each parameter of an address is, in the database that ``fill`` makes and in the one ``bare`` makes.
FILLED = {
    "projectId": "harbour", "sprintId": "harbour-now", "taskId": "harbour-now-1", "resourceName": "staging",
    "workerName": "studio", "key": "HAR-900",
}
BARE = {
    "projectId": "empty", "sprintId": "other-now", "taskId": "other-task", "resourceName": "merge",
    "workerName": "studio", "key": "HAR-900",
}


#: How an entry of the table begins, on one line or on several: the route's name and its address, each written out.
_ROUTE = re.compile(r"""\{\s*name:\s*(["'])([^"']+)\1,\s*pattern:\s*(["'])([^"']*)\3\s*[,}]""")


def routes(table: str | None = None) -> dict[str, str]:
    """Every route of the dashboard, by name: its address under ``/dashboard`` as the table writes it.

    What stands in the table and is not read as a route fails, with its text: a route passed over is a page nobody measures.
    """

    written = re.search(r"^export const ROUTES = \[$(.*?)^\];$", _TABLE.read_text(encoding="utf-8") if table is None else table, re.MULTILINE | re.DOTALL)
    assert written, "routes.js has no table that this reads"
    entries, between, depth = [""], "", 0
    for char in re.sub(r"^\s*//.*$", "", written[1], flags=re.MULTILINE):
        depth += char == "{"
        if depth:
            entries[-1] += char
        else:
            between += char
        if char == "}":
            depth -= 1
            if not depth:
                entries.append("")
    read = [_ROUTE.match(entry) for entry in entries[:-1]]
    unread = [" ".join(entry.split()) for entry, route in zip(entries, read, strict=False) if not route] + between.replace(",", " ").split() + entries[-1].split()
    assert not unread, f"routes.js is written in a way this does not read: {' '.join(unread)}"
    found = {route[2]: route[4] for route in read}
    assert len(found) == len(read) > 0, "two routes of routes.js have one name"
    return found


def address(pattern: str, given: dict[str, str]) -> str:
    """``pattern`` with each parameter filled in. One that nobody gave a value fails: a page nobody measures is worse."""

    unknown = [name for name in re.findall(r":(\w+)", pattern) if name not in given]
    assert not unknown, f"{pattern} needs {', '.join(unknown)}: give it a value in tests/one_box_support.py, with records that fill its page"
    return "/dashboard" + re.sub(r":(\w+)", lambda each: given[each[1]], pattern)


# --- The rules ---

#: What a page is made of: its blocks and their names, its filters, and what else a person chooses with.
_PAGE = HELPERS + """
const main = document.querySelector("main") ?? document.body;
const seen = (el) => shown(el) && !el.closest("[role=dialog], [role=menu]");
const every = (within, selector) => [...within.querySelectorAll(selector)].filter(seen);
/* A block is what looks like one, or is made of the block's component. */
const all = every(main, "*").filter((el) => isBlock(el) || el.matches(".section, .centred-card"));
const within = (el) => all.filter((block) => block.contains(el)).at(-1);
const read = (el) => { const copy = el.cloneNode(true); for (const each of copy.querySelectorAll(".waiting, [class*=__count], [class*=__note], .visually-hidden")) each.remove(); return copy.textContent.trim().replace(/\\s+/g, " "); };

/* A block's title is the heading it is labelled by, where it can be read, or one at its very top. */
const titleOf = (block) => {
    const by = document.getElementById(block.getAttribute("aria-labelledby") ?? "");
    if (by && block.contains(by)) return seen(by) ? by : null;
    const top = block.getBoundingClientRect().top;
    return every(block, "h1, h2, h3").find((each) => within(each) === block && !each.closest(".group, .board") && each.getBoundingClientRect().top - top < 40) ?? null;
};
const name = (block) => {
    const title = titleOf(block);
    if (title) return `"${read(title)}"`;
    return block.getAttribute("aria-label") ? `"${block.getAttribute("aria-label")}" (which has no title)` : `the block that begins with "${says(block)}"`;
};
const called = (el) => `"${(el.getAttribute("aria-label") ?? el.labels?.[0]?.textContent ?? el.textContent).trim().replace(/\\s+/g, " ").slice(0, 60)}"`;
const FILTER = "[role=search], search";
/* What a person chooses with, whether or not the page says that it is a filter. What is sent by a form and a row's own field are apart:
   they say what one thing is, and not what a list shows. A menu is a choice when one of its items is the current one, which only an open one says. */
const CHOICE = "select, textarea, input, [aria-pressed], [role=switch], [role=radio], [role=checkbox], [role=combobox]", SENT = "form:has([type=submit], button:not([type])), tbody";
const VIEW = /^View: /;
const choices = () => [...main.querySelectorAll(CHOICE)].filter((el) => [el, ...(el.labels ?? [])].some(seen) && (el.closest(FILTER) || !el.closest(SENT)));
const menus = () => every(main, "[aria-haspopup]").filter((el) => !el.closest(SENT) && !(el.closest(".tabs") && VIEW.test(el.getAttribute("aria-label") ?? "")));
const used = () => [...choices(), ...menus()].filter((el) => !el.disabled).sort((a, b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
/* Buttons of which one is pressed are one choice, called what their group is. */
const chosenBy = (el) => called(el.closest("[role=group][aria-label], [role=radiogroup][aria-label]") ?? el);
const PRESSED = "[aria-pressed], [role=switch], [role=radio], [role=checkbox], [type=radio], [type=checkbox]";
const isOn = (el) => el.checked ?? [el.getAttribute("aria-pressed"), el.getAttribute("aria-checked")].includes("true");
/* The one of a few that is on, where one is. */
const onOf = (el) => {
    const few = el.type === "radio" && el.name ? main.querySelectorAll(`[type=radio][name="${CSS.escape(el.name)}"]`) : el.closest("[role=group], [role=radiogroup]")?.querySelectorAll(PRESSED) ?? [];
    const on = [...few].filter(isOn);
    return few.length > 1 && on.length === 1 ? on[0] : null;
};
"""

_DIVIDED = """() => {
%s
const nextList = (el) => all.find((block) => el.compareDocumentPosition(block) & Node.DOCUMENT_POSITION_FOLLOWING);
const found = [];
const fault = (rule, what) => found.push(`${rule}: ${what}`);

const PAGER = ".list-pager", LIST = "table, ol, ul, [role=list], .board, .empty";
const TABS = ".tabs, [role=tablist], nav:has(a[aria-current=page])";
const lists = (block) => every(block, LIST).filter((each) => !each.closest(`${FILTER}, ${PAGER}`));

/* Tabs stand on the page. */
for (const tabs of every(main, TABS)) {
    if (within(tabs) && !tabs.parentElement.closest(TABS)) fault("tabs in a block", `the tabs ${called(tabs.querySelector("nav[aria-label]") ?? tabs)} are in ${name(within(tabs))}`);
}

/* A filter and a pager are in the block of their list, and a filter is its first row. */
for (const filter of every(main, FILTER)) {
    const block = within(filter);
    if (!block || lists(block).length === 0) {
        const list = nextList(filter);
        fault("a filter apart from its list", `${called(filter)} is ${block ? `alone in ${name(block)}` : "outside every block"}${list ? `, and what it filters in ${name(list)}` : ""}`);
    } else if (every(block, "*").some((each) => !each.contains(filter) && !filter.contains(each) && each !== titleOf(block) && !each.closest(".section-heading") && each.compareDocumentPosition(filter) & Node.DOCUMENT_POSITION_FOLLOWING)) {
        fault("a filter apart from its list", `${called(filter)} is not the first row of ${name(block)}`);
    }
}
/* What narrows a list and does not say that it is a filter: nothing is chosen on the page itself. How a list is drawn is a view, and is on the
   tabs' line. One in a block with another list says so only when it is used (reach_of_the_filters). */
const apart = new Set();
for (const each of [...choices(), ...every(main, "input[type=search]"), ...menus().filter((el) => el.closest(".tabs"))].filter((el) => !el.closest(FILTER))) {
    if (each.closest(".tabs")) apart.add(`${chosenBy(each)} is on the tabs' line`);
    else if (!within(each)) apart.add(`${chosenBy(each)} is outside every block${nextList(each) ? `, and what it filters in ${name(nextList(each))}` : ""}`);
    else if (each.matches("input[type=search]")) apart.add(`${called(each)} is not in the first row of a list`);
}
for (const what of apart) fault("a filter apart from its list", what);
for (const pager of every(main, PAGER)) {
    const block = within(pager);
    if (!block || lists(block).length === 0) fault("a pager apart from its list", `${called(pager)} is ${block ? `alone in ${name(block)}` : "outside every block"}`);
}

/* A block has a title, or it is the open tab's one list. */
const untitled = all.filter((block) => !titleOf(block));
for (const block of untitled) {
    /* A page that is one form alone is called what its button says (18-sign-in.html): the page's title is there for a screen reader. */
    if (all.length === 1 && document.getElementById(block.getAttribute("aria-labelledby") ?? "")?.matches("h1")) continue;
    if (untitled.length > 1) fault("a block without a title", `${name(block)}, and it is not the only one`);
    else if (block.closest("aside")) fault("a block without a title", `${name(block)}, beside the main column`);
    else if (lists(block).length === 0) fault("a block without a title", `${name(block)}, and it holds no list`);
    else if (!block.getAttribute("aria-label")) fault("a block without a title", `${name(block)}: a screen reader is told no name either`);
}

/* A block holds something: a text or a field, and not only what is pressed. */
const CONTROL = `${FILTER}, ${PAGER}, .section-heading, button, select, label, input, textarea`;
for (const block of all) {
    if (every(block, ".section-heading [aria-expanded=false]").length > 0) continue;
    const title = titleOf(block), texts = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    let holds = every(block, "dl :is(input, select, textarea, button), form :is(input, select, textarea), svg[role=img]").length > 0;
    for (let node = texts.nextNode(); node && !holds; node = texts.nextNode()) {
        const at = node.parentElement;
        holds = Boolean(node.data.trim()) && seen(at) && !title?.contains(at) && !at.closest(CONTROL);
    }
    if (!holds) fault("a block that holds only controls", name(block));
}

/* No heading says what the page's title or the open tab says already. */
const plain = (text) => text.toLowerCase().replace(/^(the|all|your|this) /, "").replace(/[\\s\\d]+$/, "").replace(/s$/, "");
const said = [...document.querySelectorAll("h1")].filter(seen).map((each) => ["the page's title", each]);
for (const tab of every(main, `${TABS} [aria-current=page]`)) said.push(["the open tab", tab]);
for (const heading of every(main, "h2, h3, h4")) {
    for (const [what, by] of said) if (plain(read(by)) === plain(read(heading))) fault("a heading that repeats", `"${read(heading)}" in ${within(heading) ? name(within(heading)) : "the page"} repeats ${what}`);
    const block = within(heading), over = block && titleOf(block);
    if (over && over !== heading && plain(read(over)) === plain(read(heading))) fault("a heading that repeats", `"${read(heading)}" repeats its block's title`);
}

/* What is opened from a list is one block, with all that belongs to it. */
for (const aside of every(main, ".with-opened__aside")) {
    const parts = all.filter((block) => aside.contains(block));
    if (parts.length > 1) fault("what is opened in more than one block", parts.map(name).join(", "));
}

/* No block is in a block. */
for (const block of all) {
    const outer = all.find((other) => other !== block && other.contains(block));
    if (outer) fault("a block in a block", `${name(block)} is in ${name(outer)}`);
}

/* On the page itself stand only its title, its goal, its tabs, a notice, the way back, and what saves a form of several blocks. */
const PAGE = "h1, .page-head, .title-row, .tabs, .notice, .page-notice, .with-opened__back, .centred, .signed-out__brand";
const loose = new Set();
const texts = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
for (let node = texts.nextNode(); node; node = texts.nextNode()) {
    const at = node.parentElement, form = at.closest("form");
    if (!node.data.trim() || !seen(at) || within(at) || at.closest(`${PAGE}, ${FILTER}, ${PAGER}, script, style`)) continue;
    if (form && all.filter((block) => form.contains(block)).length > 1 && at.closest("button")) continue;
    loose.add(says(at));
}
for (const text of loose) fault("outside every block", `"${text}"`);

/* The items of one list, its groups and the blocks of one column follow each other. A band reaches its block's border, so two side by side may touch. */
const beside = (items) => items.some((a, at) => items.slice(at + 1).some((b) => {
    const [p, q] = [a.getBoundingClientRect(), b.getBoundingClientRect()];
    return Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top) > 4 && Math.min(p.right, q.right) - Math.max(p.left, q.left) < Math.min(p.width, q.width) / 2;
}));
/* Facts of one thing (who filed it, its type) go on one line: they are no items. */
for (const list of every(main, ":is(ul, ol, tbody, [role=list]):not([class*=__facts])")) if (within(list) && beside([...list.children].filter(seen))) fault("items side by side", `the list ${called(list)} in ${name(within(list))}`);
for (const parent of new Set(all.map((block) => block.parentElement))) {
    const blocks = [...parent.children].filter((each) => all.includes(each));
    if (beside(blocks)) fault("items side by side", `the blocks ${blocks.map(name).join(", ")}`);
}
for (const block of all) if (beside(every(block, ".group"))) fault("items side by side", `the groups of ${name(block)}`);

/* A block is as tall as what it holds. */
for (const block of all) {
    let bottom = -Infinity;
    const inside = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    for (let node = inside.nextNode(); node; node = inside.nextNode()) if (node.data.trim() && seen(node.parentElement)) { const range = document.createRange(); range.selectNodeContents(node); bottom = Math.max(bottom, range.getBoundingClientRect().bottom); }
    for (const each of every(block, "input, select, textarea, button, svg, img, pre")) bottom = Math.max(bottom, each.getBoundingClientRect().bottom);
    const over = block.getBoundingClientRect().bottom - bottom;
    if (over > 40) fault("a stretched block", `${name(block)} goes on for ${Math.round(over)}px under what it holds`);
}
return { found, blocks: all.map(name) };
}""" % _PAGE

#: The names of what there is to choose with, in the page's order, and the one at a place in it.
_CHOICES = """() => {
%s
return used().map(chosenBy);
}""" % _PAGE
_NTH = """(number) => {
%s
return used()[number];
}""" % _PAGE

#: What it is: its name, its block, how it is used, and how it stands now.
_CHOICE = """(el) => {
%s
return {
    name: chosenBy(el), words: called(el).slice(1, -1), block: within(el) ? name(within(el)) : null, on: onOf(el) === el, value: el.value,
    kind: el.matches("select") ? "select" : el.matches("[aria-haspopup]") ? "menu" : el.matches(PRESSED) ? "press" : "word",
    values: [...(el.options ?? [])].filter((each) => !each.disabled).map((each) => each.value),
};
}""" % _PAGE

#: What is pressed to put it back: the one of its group that is on now, or itself.
_ON = """(el) => {
%s
return onOf(el) ?? el;
}""" % _PAGE

#: What each block says besides the one that holds what is used: by its name, when that went with what it left out. How long ago something was may go on.
_OTHERS = """(el, own) => {
%s
return all.filter((block) => el.isConnected ? !block.contains(el) : name(block) !== own).map((block) => [name(block), block.innerText.replace(/\\bnow\\b|\\d+ (s|min|h)\\b/g, "")]);
}""" % _PAGE


def divided(page: Any) -> dict[str, list[str]]:
    """The faults of the open page, and the names of its blocks in order."""

    return page.evaluate(_DIVIDED)


def faults(page: Any) -> list[str]:
    return divided(page)["found"]


def _uses(page: Any, choice: Any, is_: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """Each way to use ``choice``: what is chosen, how, and how it is put back to what it was."""

    if is_["kind"] == "word":
        return [("no such words", lambda: choice.fill("no such words"), lambda: choice.fill(is_["value"]))]
    if is_["kind"] == "select":
        return [(value, lambda value=value: choice.select_option(value), lambda: choice.select_option(is_["value"])) for value in is_["values"] if value != is_["value"]]
    if is_["kind"] == "press":
        # The one of a few that is on is pressed to put each of the others back.
        return [] if is_["on"] else [(is_["words"], choice.click, choice.evaluate_handle(_ON).as_element().click)]
    items = page.locator("[role=menu] [role^=menuitem]")
    choice.click()
    words = items.all_inner_texts()
    now = items.evaluate_all("(all) => all.findIndex((each) => each.matches('[aria-current], [aria-checked=true]'))")
    page.keyboard.press("Escape")

    def pick(number: int) -> None:
        choice.click()
        items.nth(number).click()

    return [(word, lambda number=number: pick(number), lambda: pick(now)) for number, word in enumerate(words) if now not in (-1, number)]


def reach_of_the_filters(page: Any) -> Iterator[str]:
    """What is chosen in one block and changes another, and what breaks once a choice leaves nothing.

    A choice that does not say it is a filter, and a list in two blocks, may look right by every rule of ``faults``.
    Used, each gives itself away. Every one is used from the page as it was opened, and put back. Nothing is saved
    meanwhile: what only writes a record filters nothing, and the records are every test's.
    """

    asked: set[Any] = set()

    def settle() -> None:
        """Until what was typed is taken as it is, and every answer to it is here and shown."""
        page.wait_for_timeout(300)
        for _ in range(200):
            if not asked:
                break
            page.wait_for_timeout(50)
        assert not asked, f"{page.url}: no answer from {', '.join(each.url for each in asked)}"
        page.wait_for_timeout(50)

    def refuse(route: Any) -> None:
        if route.request.method in ("GET", "HEAD"):
            route.fallback()
        else:
            route.fulfill(status=409, json={"error": "Nothing is saved here.", "code": "conflict"})

    page.on("request", lambda request: asked.add(request) if request.resource_type == "fetch" else None)
    page.on("requestfinished", asked.discard)
    page.on("requestfailed", asked.discard)
    page.route("**/api/v1/**", refuse)
    names = page.evaluate(_CHOICES)
    for number, name in enumerate(names):
        # Each is looked up anew: what a list was narrowed away with is made again when it comes back.
        assert page.evaluate(_CHOICES) == names, f"{page.url}: what was chosen before {name} could not be put back"
        choice = page.evaluate_handle(_NTH, number).as_element()
        is_ = choice.evaluate(_CHOICE)
        uses = _uses(page, choice, is_)
        if is_["block"] is None:
            if uses and is_["kind"] == "menu":
                yield f"a filter apart from its list: {is_['name']} is outside every block"
            continue
        for what, use, back in uses:
            before = choice.evaluate(_OTHERS, is_["block"])
            use()
            settle()
            after = choice.evaluate(_OTHERS, is_["block"])
            changed = [block for block, text in [*before, *after] if ([block, text] in before) != ([block, text] in after)]
            if changed:
                yield f"a filter apart from its list: {is_['name']} is in {is_['block']}, and what it filters in {', '.join(dict.fromkeys(changed))} (used with {what!r})"
            yield from (f"with {what!r} in {is_['name']}, {fault}" for fault in faults(page))
            back()
            settle()
    page.unroute("**/api/v1/**", refuse)


#: One fault of each kind, made on a page as it is served: where, the change, and what is said of it.
#: ``block(name)`` is the block of that name, ``made(html)`` a new one with it after the last, ``other()`` one with a
#: title and a text of its own before the first.
ON_PURPOSE = {
    "a tab bar inside a block": (
        "/projects/:projectId/backlog", "block('Tasks of the backlog').prepend(document.querySelector('.tabs'))",
        'tabs in a block: the tabs "Backlog" are in "Tasks of the backlog"'),
    "a filter in a block of its own": (
        "/projects/:projectId/backlog", "const list = block('Tasks of the backlog'), row = list.querySelector('.control-line'); list.before(made('')); list.previousSibling.append(row)",
        'a filter apart from its list: "Filter the backlog" is alone in the block that begins with "Filter the backlog", and what it filters in "Tasks of the backlog"'),
    "a filter on the page": (
        "/projects/:projectId/findings", "const list = block('Findings'); list.before(list.querySelector('.control-line'))",
        'a filter apart from its list: "Filter findings" is outside every block, and what it filters in "Findings"'),
    "a filter on the tabs' line": (
        "/sprints/:sprintId/activity", "document.querySelector('.tabs').append(block('Activity').querySelector('.filter-group'))",
        'a filter apart from its list: "Show" is on the tabs\' line'),
    "a select on the page over its list": (
        "/projects/:projectId/findings", "const list = block('Findings'); list.before(list.querySelector('[aria-label=\"Filter by state\"]'))",
        'a filter apart from its list: "Filter by state" is outside every block, and what it filters in "Findings"'),
    "a select in another block that also holds text": (
        "/projects/:projectId/findings", "other().append(block('Findings').querySelector('[aria-label=\"Filter by state\"]'))",
        'a filter apart from its list: "Filter by state" is in "Harbours", and what it filters in "Findings"'),
    "pressed buttons on the page over their list": (
        "/sprints/:sprintId/activity", "const list = block('Activity'); list.before(list.querySelector('.filter-group'))",
        'a filter apart from its list: "Show" is outside every block, and what it filters in "Activity"'),
    "pressed buttons in another block's band": (
        "/sprints/:sprintId/activity", "block('Sprint').querySelector('.section-heading').append(block('Activity').querySelector('.filter-group'))",
        'a filter apart from its list: "Show" is in "Sprint", and what it filters in "Activity"'),
    "a pressed button alone in another block": (
        "/projects/:projectId/findings", "other().append(block('Findings').querySelector('.control-line [aria-pressed]'))",
        'a filter apart from its list: "Only escapes" is in "Harbours", and what it filters in "Findings"'),
    "a menu of choices on the page over its list": (
        "/projects/:projectId/activity", "const list = block('Activity'); list.before(list.querySelector('[aria-label^=Whose]').parentElement)",
        'a filter apart from its list: "Whose: Everybody" is outside every block'),
    "a menu of choices in another block": (
        "/projects/:projectId/activity", "other().append(block('Activity').querySelector('[aria-label^=Whose]').parentElement)",
        'a filter apart from its list: "Whose: Everybody" is in "Harbours", and what it filters in "Activity"'),
    "a field in another block": (
        "/projects/:projectId/activity", "const field = block('Activity').querySelector('input'); field.type = 'text'; other().append(field)",
        'a filter apart from its list: "Filter activity" is in "Harbours", and what it filters in "Activity"'),
    "a filter under its list": (
        "/projects/:projectId/activity", "const list = block('Activity'); list.append(list.querySelector('.control-line'))",
        'a filter apart from its list: "Filter activity" is not the first row of "Activity"'),
    "a pager under the block": (
        "/projects/:projectId/backlog", "const list = block('Tasks of the backlog'); list.after(list.querySelector('.list-pager'))",
        'a pager apart from its list: "Show more" is outside every block'),
    "a block without a title": (
        "/sprints/:sprintId", "block('Sprint').querySelector('.section-heading').remove()",
        "a block without a title: "),
    "a second list without a title": (
        "/projects/:projectId/settings/roles", "made('<ul><li>Developer</li></ul>')",
        'a block without a title: the block that begins with "Developer", and it is not the only one'),
    "a block that holds only controls": (
        "/projects/:projectId/settings/people", "made('<div class=section-heading><h2 class=section-heading__title>Actions</h2></div><button class=button>Add a person</button>')",
        'a block that holds only controls: "Actions"'),
    "a heading that repeats the tab": (
        "/projects/:projectId/settings/roles", "block('Roles').insertAdjacentHTML('afterbegin', '<div class=section-heading><h2 class=section-heading__title>Roles</h2></div>')",
        'a heading that repeats: "Roles" in "Roles" repeats the open tab'),
    "a heading that repeats the page's title": (
        "/projects/:projectId/activity", "block('Activity').insertAdjacentHTML('afterbegin', '<div class=section-heading><h2 class=section-heading__title>Activity</h2></div>')",
        'a heading that repeats: "Activity" in "Activity" repeats the page\'s title'),
    "a block inside a block": (
        "/sprints/:sprintId", "block('Tasks').append(block('Sprint'))",
        'a block in a block: "Sprint" is in "Tasks"'),
    "a sentence outside every block": (
        "/projects/:projectId/settings/people", "block('People').insertAdjacentHTML('afterend', '<p>Nobody else is in it.</p>')",
        'outside every block: "Nobody else is in it."'),
    "the items of a list side by side": (
        "/tasks/:taskId", "Object.assign(block('Acceptance criteria').querySelector('ul, ol').style, { display: 'grid', gridTemplateColumns: '1fr 1fr' })",
        "items side by side: the list "),
    "two groups side by side": (
        "/sprints/:sprintId", "Object.assign(block('Tasks').style, { display: 'grid', gridTemplateColumns: '1fr 1fr' })",
        'items side by side: the groups of "Tasks"'),
    "a block as tall as its neighbour": (
        "/sprints/:sprintId", "block('Sprint').parentElement.style.alignSelf = 'stretch'; block('Sprint').style.flexGrow = 1",
        'a stretched block: "Sprint" goes on for '),
    "what is opened in two blocks": (
        "/projects/:projectId/backlog?task=harbour-later-9", "const opened = document.querySelector('.with-opened__aside'); const facts = made('<div class=section-heading><h2 class=section-heading__title>Facts</h2></div>'); facts.append(opened.querySelector('dl')); opened.append(facts)",
        'what is opened in more than one block: '),
}

_MAKE = """(change) => {
%s
const block = (name) => blocks().find((each) => (each.getAttribute("aria-label") ?? each.querySelector(".section-heading__title")?.textContent ?? "").trim().startsWith(name));
const made = (html) => { const last = blocks().at(-1), one = Object.assign(document.createElement("section"), { className: "section", innerHTML: html }); last.after(one); return one; };
const other = () => { const one = made("<div class=section-heading><h2 class=section-heading__title>Harbours</h2></div><p>Two harbours are open.</p>"); blocks()[0].before(one); return one; };
new Function("block", "made", "other", change)(block, made, other);
}""" % HELPERS


def break_on_purpose(page: Any, fault: str) -> None:
    page.evaluate(_MAKE, ON_PURPOSE[fault][1])


# --- The records ---

_DAY = "2026-12-{:02d}T{:02d}:{:02d}:00Z"


def repository(folder: Path) -> Path:
    """A checkout whose branch ``feat/seats`` changed files in more than one folder."""

    def git(*words: str) -> None:
        who = ("-c", "user.name=Tester", "-c", "user.email=tester@example.com", "-c", "commit.gpgsign=false")
        subprocess.run(["git", "-C", str(folder), *who, *words], check=True, capture_output=True)

    git("init", "-q")
    git("symbolic-ref", "HEAD", "refs/heads/main")
    (folder / "README.md").write_text("Harbour\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "chore: begin")
    git("checkout", "-qb", "feat/seats")
    for number in range(8):
        path = folder / ("src/seats" if number % 2 else "tests") / f"part{number}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"SEATS = {number}\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "feat: seats")
    git("checkout", "-q", "main")
    return folder


def fill(database: str, folder: Path) -> dict[str, str]:
    """Records for every page: more of each list than one page of it shows, and something in every group. Returns a password link's secret."""

    with ForemanStore(database) as store:
        store.initialize()
        settings = {"default_model": "claude-sonnet", "task_selection_mode": "autonomous", "triage": "human", "notes": True}
        store.save_project(Project(id="harbour", name="Harbour", repo_path=str(repository(folder)), workflow_id="development", settings=settings))
        store.save_project(Project(id="lighthouse", name="Lighthouse", repo_path="/tmp/lighthouse", workflow_id="development"))
        store.save_project(Project(id="idle", name="Idle", repo_path="/tmp/idle", workflow_id="development"))

        def sprint(name: str, status: str, project: str = "harbour", **more: Any) -> None:
            store.save_sprint(Sprint(id=name, project_id=project, title=f"The sprint {name}", goal="Seats are held while they are paid for.", status=status, **more))

        def task(name: str, sprint_id: str, status: str, project: str = "harbour", **more: Any) -> Task:
            values = {
                "title": f"Say what {name} does, in words that are read on one line or two", "description": "A seat is held while it is paid for.",
                "acceptance_criteria": "- It is held\n- It is let go", "created_by": "agent:developer", **more}
            return store.save_task(Task(id=name, sprint_id=sprint_id, project_id=project, status=status, **values))

        sprint("harbour-now", "active", started_at=_DAY.format(20, 8, 0))
        for name, status, more in (
            ("harbour-now-1", "in_progress", {"branch_name": "feat/seats", "workflow_current_step": "develop"}),
            ("harbour-now-2", "blocked", {"blocked_reason": "Which store holds it?"}),
            ("harbour-now-3", "todo", {}), ("harbour-now-4", "todo", {"depends_on_task_ids": ["harbour-now-3"]}),
            ("harbour-now-5", "done", {}), ("harbour-now-6", "cancelled", {}),
        ):
            task(name, "harbour-now", status, **more)
        for number in range(1, 3):
            sprint(f"harbour-next-{number}", "planned", order_index=number)
            task(f"harbour-next-{number}-1", f"harbour-next-{number}", "todo")
        for number in range(1, 15):
            sprint(f"harbour-past-{number}", "completed", started_at=_DAY.format(number, 8, 0), completed_at=_DAY.format(number, 18, 0))
            task(f"harbour-past-{number}-1", f"harbour-past-{number}", "done")
        backlog = store.ensure_backlog("harbour", created_at=_DAY.format(1, 8, 0)).id
        for number in range(30):
            task(f"harbour-later-{number}", backlog, "triage" if number < 3 else "todo", priority=number)

        # Two projects have a thing of one key.
        task("harbour-same", backlog, "todo", task_key="HAR-900")
        task("lighthouse-same", store.ensure_backlog("lighthouse", created_at=_DAY.format(1, 8, 0)).id, "todo", "lighthouse", task_key="HAR-900")

        for number in range(30):
            began = _DAY.format(21 + number // 10, 8 + number % 10, 0)
            running = number == 29
            run = store.save_run(Run(
                id=f"run-{number}", task_id="harbour-now-1", project_id="harbour", role_id="developer" if number % 2 else "code_reviewer",
                workflow_step="develop" if number % 2 else "review", agent_backend="claude_code", model="claude-opus", branch_name="feat/seats",
                status="running" if running else "completed", outcome=None if running else "done" if number % 2 else "deny",
                outcome_detail=None if running else "The seat is let go too early.", cost_usd=0.4, duration_ms=480_000, started_at=began,
                created_at=began, completed_at=None if running else began.replace(":00:00", ":08:00"), prompt_text="Hold the seat.\nThen say so."))
            store.save_event(Event(id=f"said-{number}", run_id=run.id, task_id=run.task_id, project_id="harbour", event_type="agent.message",
                                   timestamp=began, role_id=run.role_id, payload={"text": "The seat is held now."}))
        store.write_moves_alone([
            Transition(id=f"move-{number}", project_id="harbour", owner_kind="task", owner_id="harbour-now-1", from_step="develop" if number % 2 else "review",
                       to_step="review" if number % 2 else "develop", outcome="done" if number % 2 else "deny", made_by="step", at=_DAY.format(22, 8, number),
                       run_id=f"run-{number}", visit=number // 2 + 1)
            for number in range(20)
        ])

        for number in range(60):
            decided = {"decision": "declined", "decline_reason": "Not so", "decided_by": "tester", "decided_at": _DAY.format(20, 9, 0)} if number > 56 else {}
            store.save_finding(Finding(
                id=f"finding-{number}", project_id="harbour", finding_key=f"HAR-F{number + 1}", title=f"The fare table is read again for every row, {number}",
                severity="S1" if number < 2 else "S3", source="agent", reported_by="agent:developer", match_key=f"m{number}", created_at=_DAY.format(19, 9, number),
                detail="It is read once for each row, and once would do.", evidence="Read `fares.py`.", path="src/fares.py", found_commit="b232eb1aa0c0ffee",
                introduced_by="harbour-past-1-1" if number == 0 else None, **decided))

        # A step holds it, and two wait their turn.
        staging = resources.add_resource(store, "staging", holders=1, host_level=True).id
        resources.use_server_resource(store, "staging", "harbour")
        for number in (1, 3, 4):
            store.take_resources(project_id="harbour", task_id=f"harbour-now-{number}", step="test", holder_id="engine", lease_token="t",
                                 needs=("staging",), plans=((staging,),), lease_seconds=86_400, lapse_seconds=86_400)

        for number, (state, about) in enumerate([
            ("reported", ("project", None)), ("reported", ("backend", "codex")), ("kept", ("project", None)), ("kept", ("worker", "w-studio")),
            ("kept", ("resource", staging)), ("discarded", ("project", None)),
        ]):
            when = _DAY.format(18, 9, number)
            store.save_note(Note(
                id=f"note-{number}", project_id="harbour", note_key="", text=f"When the ferry is late, ask it again, {number}.", about_kind=about[0], about_id=about[1],
                state=state, created_at=when, updated_at=when, author_kind="person", person="tester", kept_by="tester" if state == "kept" else None,
                kept_at=when if state == "kept" else None, discarded_by="tester" if state == "discarded" else None,
                discard_reason="It was fixed" if state == "discarded" else None, discarded_at=when if state == "discarded" else None))

        for name in ("studio", "yard"):
            store.save_worker(Worker(id=f"w-{name}", name=name, labels=["windows"], project_ids=["harbour"], credential_hash=name, created_by="tester",
                                     created_at=_DAY.format(1, 8, 0), enrolled_at=_DAY.format(1, 8, 0), last_seen_at=_DAY.format(24, 8, 0)))
        store.save_resource(Resource(id="r-gpu", name="gpu", place="worker", worker_id="w-studio"))
        store.save_resource(Resource(id="r-bucket", name="bucket", place="project", project_id="harbour", reported_by="agent:developer",
                                     made_by_task=MakingTask("harbour-now-5", store.get_task("harbour-now-5").task_key or "", "harbour"), remove_how="dropdb bucket"))
        return {**FILLED, "secret": people.add_person(store, login="ada", name="Ada Lovelace", administrator=False, actor="tests").secret}


def bare(database: str) -> dict[str, str]:
    """A project with nothing in it, and another with a sprint without tasks and a task nobody said anything of."""

    with ForemanStore(database) as store:
        store.initialize()
        store.save_project(Project(id="empty", name="Empty", repo_path="/tmp/nowhere", workflow_id="development"))
        store.save_project(Project(id="other", name="Other", repo_path="/tmp/nowhere-else", workflow_id="development"))
        store.save_sprint(Sprint(id="other-now", project_id="other", title="A sprint without tasks", status="planned"))
        store.save_sprint(Sprint(id="other-next", project_id="other", title="A sprint", status="planned"))
        store.save_task(Task(id="other-task", sprint_id="other-next", project_id="other", title="A task", status="todo"))
        return {**BARE, "secret": "no-such-link"}
