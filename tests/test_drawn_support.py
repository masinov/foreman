"""No browser test measures a page before ``drawn`` (``tests/drawn_support.py``) has said that it is drawn (FOR-417).

Read from the source, so it holds in an ordinary run too, where the browser tests are skipped.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

HERE = Path(__file__).parent
FILES = ("test_e2e.py", "look_support.py", "one_box_support.py")

#: What changes how a page is drawn, or opens another.
CHANGES = {
    "goto", "reload", "go_back", "go_forward", "set_viewport_size", "click", "dblclick", "tap", "press", "type", "fill", "check", "uncheck",
    "select_option", "focus", "hover", "scroll_into_view_if_needed", "add_style_tag",
}
#: What measures or reads the page as it is at that moment, and what does when its script, or a script that stands under
#: another name, reads one of these.
MEASURES = {"bounding_box", "screenshot", "all", "count", "all_inner_texts", "all_text_contents", "is_visible", "is_hidden", "is_enabled", "is_checked"}
SCRIPTS = {"evaluate", "evaluate_all"}
SIZES = re.compile(r"getBoundingClientRect|getClientRects|getComputedStyle|elementFromPoint|(scroll|client|offset|inner)(Width|Height|Left|Top)|\bscroll[XY]\b")


def _name(call: ast.Call) -> str:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _calls(function: ast.AST) -> list[ast.Call]:
    """Every call in ``function`` in the order they are made: one in another's arguments is made before it."""

    return sorted((each for each in ast.walk(function) if isinstance(each, ast.Call)), key=lambda each: (each.end_lineno, each.end_col_offset))


def _measures(call: ast.Call) -> bool:
    if _name(call) not in SCRIPTS:
        return _name(call) in MEASURES and isinstance(call.func, ast.Attribute)
    script = call.args[0]
    return not isinstance(script, ast.Constant) or bool(SIZES.search(script.value))


def _functions(source: str) -> list[ast.FunctionDef]:
    tree = ast.parse(source)
    return [each for holder in (tree, *(each for each in tree.body if isinstance(each, ast.ClassDef))) for each in holder.body if isinstance(each, ast.FunctionDef)]


def _ends_drawn(function: ast.FunctionDef, waiting: set[str]) -> bool:
    """Whether it has waited since it last opened or changed the page."""

    told = [_name(call) in waiting for call in _calls(function) if _name(call) in waiting | CHANGES]
    return told[-1:] == [True]


def _waiting(functions: list[ast.FunctionDef]) -> set[str]:
    """``drawn``, and the name of each function that has waited by it when it ends: every one of that name has."""

    found, before = {"drawn"}, set()
    while found != before:
        before = found
        found = {"drawn", *(each.name for each in functions)} - {each.name for each in functions if not _ends_drawn(each, before)}
    return found


def too_early(sources: list[str]) -> list[str]:
    """Each measurement of a page that was opened or changed and not waited for since: its function and its line."""

    functions = [each for source in sources for each in _functions(source)]
    waiting, found = _waiting(functions), []
    for function in functions:
        is_drawn = not function.name.startswith("test_")
        for call in _calls(function):
            if _name(call) in waiting:
                is_drawn = True
            elif _name(call) in CHANGES:
                is_drawn = False
            elif _measures(call) and not is_drawn:
                found.append(f"{function.name}, line {call.lineno}")
    return found


def test_every_measurement_waits_until_the_page_is_drawn() -> None:
    assert too_early([(HERE / name).read_text(encoding="utf-8") for name in FILES]) == [], "call drawn(page) before it"


def test_one_that_does_not_wait_is_found() -> None:
    source = '''
def test_at_once(page):
    page.goto("/")
    assert page.evaluate("document.documentElement.scrollWidth") == 390

def test_after_a_press(page):
    page.goto("/")
    drawn(page)
    page.get_by_role("button").click()
    assert page.locator("main").bounding_box()["y"] == 20

def opened(page):
    page.goto("/")
    drawn(page)

def test_waits(page):
    opened(page)
    assert page.locator("main").bounding_box()["y"] == 20
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.id") == "first"
'''
    assert too_early([source]) == ["test_at_once, line 4", "test_after_a_press, line 10"]


def test_no_other_wait_is_used() -> None:
    """Neither a time nor a sign that says less: a page is drawn after it has loaded, and after the network was quiet once."""

    found = [
        f"{name}, line {call.lineno}: {_name(call)}"
        for name in FILES for function in _functions((HERE / name).read_text(encoding="utf-8")) for call in _calls(function)
        if _name(call) in ("wait_for_load_state", "wait_for_timeout")
    ]
    # What is typed in a filter is asked for only once a person has stopped typing.
    assert [each.partition(", line")[0] for each in found] == ["one_box_support.py"], found
