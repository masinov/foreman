"""Browser-driven end-to-end tests for the Foreman dashboard.

These tests require Playwright and Chromium browser binaries.  Install with:

    ./venv/bin/pip install playwright pytest-playwright
    ./venv/bin/playwright install chromium

The pytest-playwright plugin is off by default (``addopts`` in
``pyproject.toml``), so these tests are skipped in an ordinary run, as they
are when the playwright package is missing. Run them with the plugin on:

    ./venv/bin/python -m pytest -o addopts="" -n 4 tests/test_e2e.py

``docs/TESTING.md`` ("The browser tests") has the whole command. An installed
Google Chrome is used where Playwright's Chromium is not there, or with
``--browser-channel chrome``. A Postgres server is needed
(``FOREMAN_TEST_POSTGRES_URL``), and so is the built frontend. CI runs them in a
job of their own with ``FOREMAN_REQUIRE_BROWSER_TESTS=1``, where a test that would
be skipped fails (``tests/conftest.py``).

Nothing of a page is measured before ``drawn(page)`` (``tests/drawn_support.py``).

The fixture starts a real uvicorn server with a seeded Postgres database and
serves the built React frontend assets from
``foreman/dashboard_frontend_dist/``.  No Vite dev server or network access is
required: a request to another host is refused, and fails the test that made it.
"""

from __future__ import annotations

import re
import shutil
import socket
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from itertools import chain
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import pytest
except ImportError as exc:  # pragma: no cover - exercised in minimal envs.
    raise unittest.SkipTest("pytest package not installed") from exc

from foreman.domain.models import Project, Sprint, Task
from foreman.domain.resources import MakingTask, Resource
from foreman.store import ForemanStore
import look_support
import one_box_support
from drawn_support import drawn, follow
from sign_in_support import signed_in_dashboard_app

# ---------------------------------------------------------------------------
# Skip the entire module if Playwright or Chromium is unavailable.
# ---------------------------------------------------------------------------

try:
    import playwright  # noqa: F401
    from playwright.sync_api import Error as PlaywrightError, Page, expect
    _HAS_PLAYWRIGHT = True
except ImportError:
    _HAS_PLAYWRIGHT = False

pytestmark = [
    pytest.mark.skipif(not _HAS_PLAYWRIGHT, reason="playwright package not installed"),
    # A string condition is evaluated with the run's ``config``, before any
    # fixture: the plugin's ``page`` fixture does not exist when it is off.
    pytest.mark.skipif(
        "not config.pluginmanager.has_plugin('playwright')",
        reason='the pytest-playwright plugin is off; run with -o addopts=""',
    ),
]


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------

_PROJECT_ID = "e2e-project-1"
_SPRINT_ID = "e2e-sprint-1"
_TASK_TODO_ID = "e2e-task-todo"
_TASK_IP_ID = "e2e-task-inprogress"
_TASK_BLOCKED_ID = "e2e-task-blocked"
#: As long as a resource's name may be.
_LONG_NAME = "a-rather-long-bucket-name-for-the-phone-width-".ljust(63, "x")


def _seed_database(db_path: str) -> None:
    store = ForemanStore(db_path)
    store.initialize()
    try:
        project = Project(
            id=_PROJECT_ID,
            name="E2E Test Project",
            repo_path="/tmp/e2e",
            workflow_id="development",
            settings={"default_model": "claude-sonnet", "max_step_visits": 5},
        )
        store.save_project(project)

        sprint = Sprint(
            id=_SPRINT_ID,
            project_id=_PROJECT_ID,
            title="E2E Sprint One",
            goal="Validate the dashboard end to end.",
            status="active",
        )
        store.save_sprint(sprint)

        for tid, title, status in [
            (_TASK_TODO_ID, "Scaffold the database layer", "todo"),
            (_TASK_IP_ID, "Build the REST endpoints", "in_progress"),
            (_TASK_BLOCKED_ID, "Write acceptance tests", "blocked"),
        ]:
            store.save_task(
                Task(
                    id=tid,
                    sprint_id=_SPRINT_ID,
                    project_id=_PROJECT_ID,
                    title=title,
                    status=status,  # type: ignore[arg-type]
                    acceptance_criteria=f"Criteria for: {title}",
                    blocked_reason="Awaiting human approval" if status == "blocked" else None,
                )
            )
        store.save_resource(
            Resource(
                id="e2e-resource", name=_LONG_NAME, place="project", project_id=_PROJECT_ID,
                made_by_task=MakingTask(_TASK_TODO_ID, store.get_task(_TASK_TODO_ID).task_key or "", _PROJECT_ID),
                remove_how="dropdb staging\ndropuser staging",
                reported_by="agent:developer",
            )
        )
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Live server fixture
# ---------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _is_elsewhere(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme not in ("data", "blob", "about") and parts.hostname not in ("127.0.0.1", "localhost")


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, browser_type):
    """The browser a person has: its text as wide, and Google Chrome where Playwright's own Chromium is not installed."""

    if browser_type.name != "chromium":
        return browser_type_launch_args
    # Playwright's headless Chromium fits every letter to whole pixels, unless it is told not to: a line of
    # Hanken Grotesk is 4% longer there than in a window, and a title takes a line more (FOR-417).
    options = {**browser_type_launch_args, "args": [*browser_type_launch_args.get("args", []), "--font-render-hinting=none"]}
    if not options.get("channel"):
        try:
            browser_type.launch(**options).close()
        except PlaywrightError as exc:
            if "Executable doesn't exist" not in str(exc) or not shutil.which("google-chrome"):
                raise
            options["channel"] = "chrome"
    return options


@pytest.fixture(autouse=True)
def nothing_from_another_host(context):
    """The browser with the network to other hosts refused: a page that asks for one fails its test."""

    asked: list[str] = []

    def refuse(route) -> None:
        asked.append(route.request.url)
        route.abort()

    follow(context)
    context.route(_is_elsewhere, refuse)
    yield
    assert asked == [], "a page asked another host"


@contextmanager
def _served(postgres_server, seed: Callable[[str], Any]) -> Iterator[tuple[str, Any]]:
    """A real uvicorn dashboard server on a database that ``seed`` fills: its address, and what ``seed`` returned."""
    try:
        import uvicorn
        from foreman.api.assets import DASHBOARD_INDEX_PATH
    except ImportError as exc:
        pytest.skip(f"Dashboard backend dependencies not available: {exc}")

    if not DASHBOARD_INDEX_PATH.is_file():
        pytest.skip(
            "Built frontend assets not found. Run `npm --prefix frontend run build` first."
        )

    db_name, db_path = postgres_server.new_database(migrated=True)
    seeded = seed(db_path)

    port = _free_port()
    app = signed_in_dashboard_app(db_path, frontend_mode="dist")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait until the server is accepting connections (up to 5 s).
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    else:
        pytest.fail("Live dashboard server did not start within 5 seconds.")

    yield base_url, seeded

    server.should_exit = True
    thread.join(timeout=5)
    postgres_server.drop(db_name)


@pytest.fixture(scope="session")
def live_dashboard_url(postgres_server):
    """Start a real uvicorn dashboard server with seeded test data."""
    with _served(postgres_server, _seed_database) as (url, _):
        yield url


@pytest.fixture(scope="session")
def filled(postgres_server, tmp_path_factory):
    """A dashboard whose every page has something to show, and what the parameters of its addresses are."""
    with _served(postgres_server, lambda database: one_box_support.fill(database, tmp_path_factory.mktemp("harbour"))) as served:
        yield served


@pytest.fixture(scope="session")
def bare(postgres_server):
    """A dashboard whose pages have nothing to show, and what the parameters of its addresses are."""
    with _served(postgres_server, one_box_support.bare) as served:
        yield served


# ---------------------------------------------------------------------------
# Page fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def dashboard_page(page: Page, live_dashboard_url: str) -> Page:
    """Open the workspace (ADR-0020) and wait for its projects table."""
    page.goto(f"{live_dashboard_url}/dashboard")
    expect(page.get_by_role("link", name="E2E Test Project", exact=True)).to_be_visible(timeout=10_000)
    return page


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestTheWait:
    """``drawn``, which every test here measures after: what comes late is waited for, and what never comes is named."""

    #: What of the page of the machines is held back, and what the wait says is not there.
    LATE = {
        "a face": ("**/geist-mono-latin-*.woff2", "the face Geist Mono 400 500"),
        "the pattern": ("**/arcs-bar-*.svg", r"the picture http://127.0.0.1:[0-9]+/assets/arcs-bar-[\w-]+\.svg"),
        "an answer": ("**/api/v1/workers", "an answer from http://127.0.0.1:[0-9]+/api/v1/workers"),
    }

    @pytest.mark.parametrize("what", LATE)
    def test_what_comes_late_is_waited_for(self, page: Page, live_dashboard_url: str, what: str) -> None:
        files, said = self.LATE[what]
        held = []
        page.route(files, lambda route: held.append(route))
        # Not until it has loaded: a slow page asks for the file before that, and would load only once it is here.
        with page.expect_request(files):
            page.goto(f"{live_dashboard_url}/dashboard/machines", wait_until="commit")
        with pytest.raises(AssertionError, match=f"/dashboard/machines is not drawn after 1 s: it waits for .*{said}"):
            drawn(page, seconds=1)
        assert held
        for route in held:
            route.continue_()
        drawn(page)

    @pytest.mark.parametrize("what", ["a face", "the pattern"])
    def test_a_page_without_one_of_its_files_is_not_measured(self, page: Page, live_dashboard_url: str, what: str) -> None:
        """A refused face leaves the text in a wider one, and a refused pattern a plain frame: neither is the page."""
        files, said = self.LATE[what]
        page.route(files, lambda route: route.abort())
        page.goto(f"{live_dashboard_url}/dashboard/machines")
        with pytest.raises(AssertionError, match=f"/dashboard/machines is drawn without {said}: it could not be read"):
            drawn(page)


class TestWorkspace:

    def test_project_list_visible(self, dashboard_page: Page) -> None:
        expect(dashboard_page.get_by_role("link", name="E2E Test Project", exact=True)).to_be_visible()

    def test_text_is_in_the_faces_foreman_serves(self, dashboard_page: Page) -> None:
        """The wordmark is Fraunces 600 at 18 px and the page Hanken Grotesk, from this server's own files."""
        expect(dashboard_page.locator(".logo").first).to_be_visible()
        drawn(dashboard_page)
        seen = dashboard_page.evaluate("""() => {
            const style = getComputedStyle(document.querySelector(".logo"));
            const loaded = [...document.fonts].filter((face) => face.status === "loaded").map((face) => face.family.replaceAll('"', ""));
            const files = performance.getEntriesByType("resource").map((entry) => entry.name).filter((name) => name.endsWith(".woff2"));
            return {
                logo: [style.fontFamily.split(",")[0].replaceAll('"', ""), style.fontWeight, style.fontSize],
                text: getComputedStyle(document.body).fontFamily.split(",")[0].replaceAll('"', ""),
                loaded, hosts: [...new Set(files.map((name) => new URL(name).host))], here: location.host,
            };
        }""")
        assert seen["logo"] == ["Fraunces", "600", "18px"]
        assert seen["text"] in seen["loaded"] and "Fraunces" in seen["loaded"]
        assert seen["hosts"] == [seen["here"]]

    def test_page_title_set(self, dashboard_page: Page) -> None:
        expect(dashboard_page).to_have_title("Workspace \u00b7 Foreman")


class TestTheFrame:
    """The left bar, the top bar and the bands, as wide as the window is."""

    _LONG = "The dashboard's second round: the layout, and every page beside its drawing at four widths"

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 780])
    def test_nothing_in_the_top_bar_runs_over_its_neighbour(
        self, page: Page, live_dashboard_url: str, width: int
    ) -> None:
        def long_title(route) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json={**answer.json(), "title": self._LONG})

        page.route(f"**/api/v1/sprints/{_SPRINT_ID}", long_title)
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/sprints/{_SPRINT_ID}")
        strip = page.locator(".strip")
        expect(strip.get_by_role("link", name="Back to Sprints")).to_be_visible()
        expect(strip.get_by_role("button", name="Pause")).to_be_visible()
        drawn(page)
        seen = strip.evaluate("""(strip) => {
            const boxes = [...strip.querySelectorAll(":is(h1, button, a, .page-state)")]
                .filter((each) => !each.parentElement.closest("button, a, .page-state"))
                .map((each) => [each.textContent.trim() || each.getAttribute("aria-label"), each.getBoundingClientRect()])
                .filter(([, box]) => box.width > 0);
            const over = boxes.slice(1).filter(([, box], at) => box.left < boxes[at][1].right - 0.5).map(([name]) => name);
            return { count: boxes.length, over, end: boxes.at(-1)[1].right <= innerWidth, sideways: document.documentElement.scrollWidth > innerWidth };
        }""")
        assert seen.pop("count") >= 5
        assert seen == {"over": [], "end": True, "sideways": False}

    _TITLE = "Say what every step of every task did and what it rested on, in words a person who was away for weeks can follow at once"

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("title", ["A booking is kept", _TITLE], ids=["short", "120-characters"])
    def test_a_sprint_s_title_is_whole_on_its_page(self, page: Page, live_dashboard_url: str, title: str, width: int) -> None:
        def named(route) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json={**answer.json(), "title": title})

        assert len(self._TITLE) == 120
        page.route(f"**/api/v1/sprints/{_SPRINT_ID}", named)
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_dashboard_url}/dashboard/sprints/{_SPRINT_ID}")
        heading = page.get_by_role("main").get_by_role("heading", level=1, name=title)
        expect(heading).to_be_visible()
        drawn(page)
        assert heading.evaluate("""(h1) => {
            const range = document.createRange();
            range.selectNodeContents(h1);
            const words = range.getBoundingClientRect(), box = h1.getBoundingClientRect(), style = getComputedStyle(h1);
            const under = document.querySelector(".strip").getBoundingClientRect().bottom;
            return {
                cut: h1.scrollWidth > h1.clientWidth || h1.scrollHeight > h1.clientHeight + 1 || style.textOverflow === "ellipsis" || style.webkitLineClamp !== "none",
                inWindow: words.left >= 0 && words.right <= innerWidth && box.top >= under,
                overGoal: box.bottom <= document.querySelector("[aria-label=Goal]").getBoundingClientRect().top + 1,
            };
        }""") == {"cut": False, "inWindow": True, "overGoal": True}
        expect(page.locator(".strip").get_by_text(title)).to_have_count(0)

    @pytest.mark.parametrize("width", [1920, 1440, 1024])
    def test_the_frame_s_lines_go_on_in_the_left_bar(self, page: Page, live_dashboard_url: str, width: int) -> None:
        """The line under the top bar goes on under the wordmark (FOR-F477)."""
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}")
        expect(page.locator(".bar__foot")).to_be_visible()
        drawn(page)
        assert page.evaluate("""() => {
            const box = (name) => document.querySelector(name).getBoundingClientRect();
            const line = (name, side) => { const style = getComputedStyle(document.querySelector(name)); return [style[`border${side}Width`], style[`border${side}Color`]].join(" "); };
            return box(".bar__head").bottom === box(".strip").bottom && box(".bar__head").right >= box(".strip").left - 1
                && line(".bar__head", "Bottom") === line(".strip", "Bottom");
        }""")

    @pytest.mark.parametrize("width", [1920, 1280, 1024, 761])
    def test_what_is_typed_in_the_search_can_be_read(self, page: Page, live_dashboard_url: str, width: int) -> None:
        """The field gives way to the path down to its icon, and has to take its width back while it is used."""
        def long_title(route) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json={**answer.json(), "title": self._LONG})

        page.route(f"**/api/v1/sprints/{_SPRINT_ID}", long_title)
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/tasks/{_TASK_TODO_ID}")
        title = page.locator(".strip").get_by_role("link", name=self._LONG)
        expect(title).to_be_visible()
        drawn(page)
        before = title.bounding_box()
        page.keyboard.press("/")
        search = page.get_by_role("searchbox", name="Search")
        expect(search).to_be_focused()
        search.fill("dashboard layout")
        drawn(page)
        seen = search.evaluate("""(field) => {
            const style = getComputedStyle(field), box = field.getBoundingClientRect(), pen = document.createElement("canvas").getContext("2d");
            pen.font = style.font;
            const on = (x) => document.elementFromPoint(x, box.top + box.height / 2) === field;
            return {
                room: field.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) >= pen.measureText(field.value).width + 40,
                onTop: on(box.left + 4) && on(box.right - 4),
                inWindow: box.left >= 0 && box.right <= innerWidth,
            };
        }""")
        assert seen == {"room": True, "onTop": True, "inWindow": True}
        # Nothing beside it moves for it.
        assert title.bounding_box() == before
        search.fill("Scaffold")
        found = page.locator(".find__list")
        expect(found.get_by_role("link").first).to_be_visible()
        drawn(page)
        assert found.bounding_box()["x"] >= page.locator(".strip").bounding_box()["x"]

    def test_what_opens_under_the_top_bar_is_read_whole(self, page: Page, live_dashboard_url: str) -> None:
        reason = "The database is being moved to another server, so nothing may start until it answers there. " * 3

        def blocked(route) -> None:
            answer = route.fetch()
            body = answer.json()
            for project in body["projects"]:
                project["work"] = {**(project.get("work") or {}), "state": "blocked", "scope": "sprint", "by": "ana",
                                   "at": "2026-11-02T14:06:00Z", "reason": reason}
            route.fulfill(response=answer, json=body)

        page.route("**/api/v1/workspace", blocked)
        page.set_viewport_size({"width": 1024, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}")
        page.locator(".strip .work-status__toggle").click()
        detail = page.locator(".strip .work-status__detail")
        expect(detail).to_contain_text("The database is being moved")
        drawn(page)
        assert detail.evaluate("(el) => el.getBoundingClientRect().right <= innerWidth && el.scrollWidth <= el.clientWidth")

    def test_on_a_phone_the_drawer_has_the_bar_s_entries_and_search_opens(
        self, page: Page, live_dashboard_url: str
    ) -> None:
        entries = ["All projects", "Sprints", "Backlog", "Activity", "Settings"]
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}")
        bar = page.get_by_role("navigation", name="E2E Test Project")
        expect(bar.get_by_role("link")).to_have_text([re.compile(f"^{name}") for name in entries])
        page.set_viewport_size({"width": 390, "height": 844})
        expect(bar).not_to_be_visible()
        page.get_by_role("button", name="Open the menu").click()
        expect(bar.get_by_role("link")).to_have_text([re.compile(f"^{name}") for name in entries])
        page.keyboard.press("Escape")
        expect(bar).not_to_be_visible()
        search = page.locator(".strip").get_by_role("searchbox", name="Search")
        search.click()
        expect(search).to_be_focused()
        search.fill("Scaffold")
        expect(page.get_by_role("search").get_by_role("link", name=re.compile("Scaffold the database layer"))).to_be_visible()

    @pytest.mark.parametrize("path", [f"projects/{_PROJECT_ID}", f"tasks/{_TASK_TODO_ID}"])
    def test_on_a_phone_close_search_closes_the_search_and_opens_nothing(
        self, page: Page, live_dashboard_url: str, path: str
    ) -> None:
        """The side bar's button stood over the search's close button and took the tap."""
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/{path}")
        expect(page.locator(".strip__toggle")).to_be_visible()
        search = page.locator(".strip").get_by_role("searchbox", name="Search")
        search.click()
        search.fill("Scaffold")
        drawn(page)
        box = page.get_by_role("button", name="Close search").bounding_box()
        # Where a finger goes, whatever is on top there.
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        expect(search).to_have_value("")
        expect(page.get_by_role("button", name="Close search")).not_to_be_visible()
        expect(page.locator(".manager-slot[data-open=true]")).to_have_count(0)

    @pytest.mark.parametrize("width", [1440, 390])
    def test_a_long_title_found_is_read_on_two_lines(self, page: Page, live_dashboard_url: str, width: int) -> None:
        def long_titles(route) -> None:
            answer = route.fetch()
            body = answer.json()
            for task in body["tasks"]:
                task["title"] = f"Scaffold {self._LONG}, {self._LONG}"
            route.fulfill(response=answer, json=body)

        page.route(re.compile(r"/api/v1/projects/[^/]+/tasks"), long_titles)
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}")
        search = page.locator(".strip").get_by_role("searchbox", name="Search")
        search.click()
        search.fill("Scaffold")
        title = page.locator(".found__title").first
        expect(title).to_contain_text(self._LONG)
        drawn(page)
        seen = title.evaluate("""(el) => ({
            lines: Math.round(el.clientHeight / parseFloat(getComputedStyle(el).lineHeight)),
            sideways: el.scrollWidth > el.clientWidth,
        })""")
        assert seen == {"lines": 2, "sideways": False}


class TestProjectNavigation:

    def test_open_project_shows_its_active_sprint(self, dashboard_page: Page) -> None:
        dashboard_page.get_by_role("link", name="E2E Test Project", exact=True).click()
        expect(dashboard_page).to_have_url(re.compile(f"/dashboard/projects/{_PROJECT_ID}$"))
        expect(dashboard_page.get_by_role("main").get_by_text("E2E Sprint One")).to_be_visible()

    def test_task_address_shows_the_task(self, dashboard_page: Page, live_dashboard_url: str) -> None:
        dashboard_page.goto(f"{live_dashboard_url}/dashboard/tasks/{_TASK_TODO_ID}")
        main = dashboard_page.get_by_role("main")
        expect(main.get_by_role("heading", level=1, name="Scaffold the database layer", exact=True)).to_be_visible()
        expect(main.get_by_text("Criteria for: Scaffold the database layer")).to_be_visible()
        tabs = main.get_by_role("navigation", name="Task", exact=True).get_by_role("link")
        expect(tabs).to_have_text(["Overview", "Timeline", "Changes", "Checks", "Activity"])

    def test_legacy_address_is_not_found(self, dashboard_page: Page, live_dashboard_url: str) -> None:
        dashboard_page.goto(f"{live_dashboard_url}/dashboard/legacy")
        expect(dashboard_page.get_by_role("heading", name="Nothing is at this address")).to_be_visible()


class TestNewSprint:

    def _open_project(self, page: Page) -> None:
        page.get_by_role("link", name="E2E Test Project", exact=True).click()
        expect(page.get_by_role("main").get_by_text("E2E Sprint One")).to_be_visible()

    def test_new_sprint_button_opens_dialog(self, dashboard_page: Page) -> None:
        self._open_project(dashboard_page)
        dashboard_page.get_by_role("button", name="New sprint").click()
        expect(dashboard_page.get_by_role("dialog", name="New sprint")).to_be_visible()

    def test_create_sprint_appears_in_the_next_sprints(self, dashboard_page: Page) -> None:
        self._open_project(dashboard_page)
        dashboard_page.get_by_role("button", name="New sprint").click()
        dialog = dashboard_page.get_by_role("dialog", name="New sprint")
        dialog.get_by_role("textbox", name="Title").fill("E2E New Sprint")
        dialog.get_by_role("button", name="Create sprint").click()
        expect(dialog).not_to_be_visible()
        expect(dashboard_page.get_by_role("main").get_by_text("E2E New Sprint")).to_be_visible()


class TestNeedsYou:
    """Every row's button is in view, however long the title of the task's sprint is."""

    _SPRINT = (
        "The backlog's remaining work: branches kept current, the command step in the editor, "
        "and the database and CLI by address"
    )

    def test_a_long_question_on_a_phone_does_not_run_over_what_follows(self, page: Page, live_dashboard_url: str) -> None:
        asked = {
            "kind": "answer_question", "project_id": _PROJECT_ID, "project_name": "Harbour", "sprint_id": "s", "sprint_title": "A sprint",
            "task_id": "t1", "task_key": "E2E-1", "task_title": "The review page, second half: a claim, a decision and what a change touched",
            "since": "2026-11-02T14:02:00Z",
            "question": {"question": "May the two checks be corrected, and by whom? " * 30, "options": ["Yes", "No"]},
        }
        page.route("**/api/v1/**needs-you?**", lambda route: route.fulfill(json={"items": [asked], "total": 1}))
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard")
        words = page.locator(".needs-you").get_by_text(re.compile("^May the two checks"))
        expect(words).to_be_visible()
        drawn(page)
        assert words.evaluate("(words) => [getComputedStyle(words).overflow, words.clientHeight < 100]") == ["hidden", True]
        # The task's title under it leads there too, and takes nothing of Answer's height, on one line or on two.
        for width in (390, 760):
            page.set_viewport_size({"width": width, "height": 844})
            assert look_support.measure(page)["touch"] == [], width

    @pytest.mark.parametrize("width", [390, 660, 760, 1100, 1440])
    @pytest.mark.parametrize("place", ["", f"/projects/{_PROJECT_ID}"], ids=["workspace", "project"])
    def test_the_buttons_stay_beside_what_they_decide(
        self, page: Page, live_dashboard_url: str, place: str, width: int
    ) -> None:
        def item(number: int, kind: str, **more: object) -> dict:
            return {
                "kind": kind,
                "project_id": _PROJECT_ID,
                "project_name": "A project whose name is rather long",
                "sprint_id": "s",
                "sprint_title": self._SPRINT,
                "task_id": f"t{number}",
                "task_key": f"E2E-{number}",
                "task_title": "Make the test step report what happened, and say it on every page that shows the task",
                "since": "2026-11-02T14:02:00Z",
                **more,
            }

        evidence = {"tests_status": "stale", "review_outcome": "changes_requested", "head_sha": "b232eb1aa0c0ffee"}
        items = [
            item(1, "approve_plan"),
            item(2, "accept_filed_work"),
            item(3, "approve_merge", evidence=evidence),
        ]
        page.route("**/api/v1/**needs-you?**", lambda route: route.fulfill(json={"items": items, "total": 3}))
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_dashboard_url}/dashboard{place}")
        rows = page.locator(".needs-you").locator("li")
        expect(rows).to_have_count(3)
        drawn(page)
        seen = page.locator(".needs-you").evaluate("""(box) => ({
            sideways: document.documentElement.scrollWidth > window.innerWidth,
            over: [...box.querySelectorAll("li")].map((each) => each.scrollWidth - each.clientWidth),
            right: box.getBoundingClientRect().right,
            buttons: [...box.querySelectorAll("li .button")].map((each) => each.getBoundingClientRect().right),
        })""")
        assert not seen["sideways"]
        assert all(over <= 0 for over in seen["over"])
        assert len(seen["buttons"]) == 3
        assert max(seen["buttons"]) <= seen["right"]
        under = rows.first.get_by_text(self._SPRINT)
        # An item has the lines its words need: nothing in it is cut.
        assert under.evaluate("el => el.scrollWidth <= el.clientWidth")


class TestTheProjectsPages:

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("place", ["", "/finished-sprints", "/activity", "workspace"])
    def test_no_page_scrolls_sideways(self, page: Page, live_dashboard_url: str, place: str, width: int) -> None:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_dashboard_url}/dashboard{'' if place == 'workspace' else f'/projects/{_PROJECT_ID}{place}'}")
        expect(page.get_by_role("main").locator("section, p").first).to_be_visible()
        drawn(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    @pytest.mark.parametrize("place", ["workspace", "project"])
    def test_on_a_phone_a_long_reason_has_two_lines_and_the_title_all_of_its_own(
        self, page: Page, live_dashboard_url: str, place: str
    ) -> None:
        title = "The dashboard's Activity on a phone, whose rows are as tall as their two lines"
        reason = "**S2**: a whole review stood in its row, all of it amber.\n\n" * 35

        def item(number: int, **more: object) -> dict:
            return {
                "source": "run", "id": f"r{number}", "kind": "run", "at": f"2026-12-26T2{number}:29:00Z",
                "project_id": _PROJECT_ID, "project_name": "E2E", "task_id": _TASK_IP_ID, "task_key": f"E2E-{number}",
                "task_title": title, "step": "review", "role_id": "code_reviewer", "actor": "agent:code_reviewer",
                "status": "completed", "outcome": "steer", "detail": reason, "duration_ms": 480_000, "cost_usd": 2.6, **more,
            }

        blocked = {"source": "event", "task_id": None, "task_key": None, "task_title": None, "actor": "ana"}
        items = [
            item(3),
            item(2, outcome="ask"),
            item(1, outcome="approve", detail=None),
            item(0, kind="work_blocked", **blocked),
        ]
        page.route("**/api/v1/**activity?**", lambda route: route.fulfill(
            json={"items": items, "total": len(items), "who": ["agent:code_reviewer", "ana"]}))
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard{'' if place == 'workspace' else f'/projects/{_PROJECT_ID}/activity'}")
        rows = page.locator(".feed tbody tr") if place == "project" else page.get_by_role("list", name="Recent").locator("li")
        expect(rows).to_have_count(4)
        drawn(page)
        line = 20
        for index in range(3):
            row = rows.nth(index)
            # Two lines of the reason at most, two of the title, one of facts, and the row's padding.
            assert row.bounding_box()["height"] <= 5 * line + 30
            assert row.locator(".feed__about, .recent__about").evaluate("(el) => el.scrollHeight <= el.clientHeight + 1 || getComputedStyle(el).display === 'inline'")
        # A block of the workspace has no page of its own: its row opens to the reason, and closes.
        block = rows.nth(3)
        assert block.bounding_box()["height"] <= 3 * line + 30
        block.get_by_role("button").click()
        drawn(page)
        assert block.bounding_box()["height"] > 10 * line
        block.get_by_role("button").click()
        drawn(page)
        assert block.bounding_box()["height"] <= 3 * line + 30
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("place", ["", f"/projects/{_PROJECT_ID}", f"/sprints/{_SPRINT_ID}"], ids=["workspace", "project", "sprint"])
    def test_what_needs_a_person_is_first_at_every_width(self, page: Page, live_dashboard_url: str, place: str, width: int) -> None:
        """Before every other block of the page, and in the main column where there are two."""
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_dashboard_url}/dashboard{place}")
        needs = page.locator(".with-details__main .needs-you")
        expect(needs).to_have_count(1)
        drawn(page)
        assert needs.evaluate("""(needs) => {
            const first = document.querySelector("main section"), top = needs.getBoundingClientRect().top;
            const higher = [...document.querySelectorAll("main section")].filter((each) => each !== needs && each.getBoundingClientRect().top < top - 1);
            return [first === needs, higher.map((each) => each.textContent.slice(0, 40)), top < innerHeight];
        }""") == [True, [], True]

    def test_what_an_agent_says_is_on_the_page_without_a_reload(self, page: Page, live_dashboard_url: str) -> None:
        def running(route) -> None:
            answer = route.fetch()
            body = answer.json()
            for task in body["tasks"]:
                if task["id"] == _TASK_IP_ID:
                    task["workflow_current_step"] = "develop"
                    task["running"] = {"role": "developer", "started_at": "2026-11-02T14:02:00Z", "worker": None, "worker_seen_at": None,
                                       "queued": None, "last": None, "said": {"text": "Reading the endpoints.", "at": "2026-11-02T14:03:00Z"}}
            route.fulfill(response=answer, json=body)

        said = {"type": "event", "event": {"id": "e2e-said", "event_type": "agent.message", "task_id": _TASK_IP_ID,
                                           "timestamp": "2026-11-02T14:04:00Z", "payload": {"text": "The endpoints **answer** now."}}}
        # The page's own stream, answered by the test once the first message is on the page.
        page.add_init_script("""
            window.streams = [];
            window.EventSource = class extends EventTarget {
                constructor(url) { super(); this.url = url; window.streams.push(this); }
                close() {}
            };
        """)
        page.route(f"**/api/v1/sprints/{_SPRINT_ID}/tasks", running)
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}")
        row = page.get_by_role("list", name="Running tasks").get_by_role("listitem")
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Reading the endpoints.")
        page.evaluate("""(said) => {
            const event = new MessageEvent("message", { data: JSON.stringify(said) });
            for (const stream of window.streams) { stream.onmessage?.(event); stream.dispatchEvent(event); }
        }""", said)
        expect(row).to_contain_text("The endpoints answer now.")
        expect(row).not_to_contain_text("Reading the endpoints.")


#: An agent's question with two answers of one line and one of several.
_ASKED = {
    "blocked_kind": "question",
    "question": {
        "question": "Which store holds it?",
        "options": ["Postgres", "A file", "Both for now: the file as it is, and Postgres for each record that is written from today on"],
        "recommendation": {"option": 1, "why": "It is there."},
        "role_id": "developer",
        "step": "develop",
        "asked_at": "2026-11-02T14:02:00Z",
    },
}


class TestADecision:

    @pytest.mark.parametrize("width", [390, 1440])
    @pytest.mark.parametrize(
        ("task_id", "changes"),
        [
            (_TASK_BLOCKED_ID, {}),
            (_TASK_TODO_ID, {"in_backlog": True, "status": "todo"}),
            (_TASK_BLOCKED_ID, _ASKED),
        ],
        ids=["decision", "backlog", "question"],
    )
    def test_is_a_block_of_its_own_between_the_title_and_the_tabs(
        self, page: Page, live_dashboard_url: str, task_id: str, changes: dict, width: int
    ) -> None:
        def as_waiting(route) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json={**answer.json(), **changes})

        page.route(f"**/api/v1/tasks/{task_id}", as_waiting)
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/tasks/{task_id}")
        decision = page.locator("main .decision")
        expect(decision).to_be_visible()
        assert (decision.get_attribute("class") == "decision decision--question") == ("question" in changes)
        drawn(page)
        seen = decision.evaluate("""(el) => {
            const block = el.closest(".section"), box = block.getBoundingClientRect(), main = el.closest("main").getBoundingClientRect();
            const title = document.querySelector("h1").getBoundingClientRect(), tabs = document.querySelector(".tabs").getBoundingClientRect();
            return {
                lightest: block.matches(".section--needs"),
                named: block.querySelector(".section-heading__title").textContent,
                white: block.querySelectorAll(".button--primary").length,
                between: title.bottom <= box.top && box.bottom <= tabs.top,
                edges: [box.left - main.left, main.right - box.right],
            };
        }""")
        gap = 12 if width == 390 else 20
        # Work that was accepted waits for nobody: it is planned when somebody wants to.
        waits = "in_backlog" not in changes
        assert seen.pop("named").startswith("Needs you" if waits else "Plan this into a sprint?")
        assert seen == {"lightest": waits, "white": 1 if waits else 0, "between": True, "edges": [gap, gap]}


class TestResourcesOnAPhone:

    @pytest.mark.parametrize("page_of", ["", f"/{_LONG_NAME}"], ids=["list", "page"])
    def test_not_confirmed_beside_a_long_name_is_read_whole(
        self, page: Page, live_dashboard_url: str, page_of: str
    ) -> None:
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}/resources{page_of}")
        mark = page.get_by_role("main").get_by_text("Not confirmed", exact=True)
        expect(mark).to_be_visible()
        drawn(page)
        # On one line, and inside every box it is in: none cuts it off.
        assert mark.evaluate("""(el) => {
            const box = el.getBoundingClientRect();
            const lines = el.getClientRects().length;
            const range = document.createRange();
            range.selectNodeContents(el);
            let whole = lines === 1 && range.getClientRects().length === 1 && box.right <= window.innerWidth;
            for (let up = el.parentElement; up; up = up.parentElement) {
                // A box that lets what is wider show cuts nothing: a row's ground reaches past its table.
                if (getComputedStyle(up).display === "inline" || getComputedStyle(up).overflowX === "visible") continue;
                const edge = up.getBoundingClientRect();
                if (up.scrollWidth > up.clientWidth || box.right > edge.right || box.left < edge.left) whole = false;
            }
            return whole;
        }""")

    def test_how_to_remove_a_resource_keeps_its_lines_on_the_task(self, page: Page, live_dashboard_url: str) -> None:
        page.goto(f"{live_dashboard_url}/dashboard/tasks/{_TASK_TODO_ID}")
        text = page.get_by_role("main").get_by_text("dropdb staging")
        assert text.inner_text() == "dropdb staging\ndropuser staging"


class TestSprintListAndBoard:
    """A sprint's list and board as drawn (docs/design/look/02, 03 and 08), with a task that waits for a resource."""

    WAIT = re.compile("[Aa]fter FOR-258, which has Staging environment")

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        # A page reads its tasks again by itself: one still being answered is no failure.
        page.unroute_all(behavior="ignoreErrors")

    def _open(self, page: Page, url: str, path: str, width: int) -> None:
        waiting = {
            "workflow_current_step": "test",
            "step_running": False,
            "waits_for_resources": {
                "step": "test", "asked_at": "2026-11-02T14:06:00Z", "needs": ["staging"], "words": "",
                "waits_for": [{"name": "Staging environment", "place": "server", "held_by": ["FOR-258"], "cap": None}],
            },
        }
        since = "2026-11-02T14:06:00Z"
        needs_you = {
            "kind": "approve_merge", "project_id": _PROJECT_ID, "project_name": "E2E", "sprint_id": _SPRINT_ID, "sprint_title": "E2E",
            "task_id": _TASK_BLOCKED_ID, "task_key": "FOR-377", "task_title": "Decide how long a seat stays held", "since": since,
            "evidence": {"tests_status": "passed", "review_outcome": "approved", "head_sha": "b232eb1aa0c0ffee"},
        }
        page.route(
            f"**/api/v1/sprints/{_SPRINT_ID}/needs-you**", lambda route: route.fulfill(json={"items": [needs_you], "total": 1})
        )
        merge = {"workflow_current_step": "merge_approval", "awaiting_human_gate": True, "gate_policy": "merge_approval",
                 "checks": {"tests": "passed", "review": "approve", "commit": "b232eb1aa0c0ffee"}}

        def as_waiting(route) -> None:
            answer = route.fetch()
            body = answer.json()
            for task in body["tasks"]:
                task.update({_TASK_IP_ID: waiting, _TASK_BLOCKED_ID: merge}.get(task["id"], {}))
            route.fulfill(response=answer, json=body)

        page.route(f"**/api/v1/sprints/{_SPRINT_ID}/tasks", as_waiting)
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{url}/dashboard/sprints/{_SPRINT_ID}{path}")
        expect(self._wait(page)).to_be_visible()
        drawn(page)

    def _wait(self, page: Page):
        # A card parts the key from the words around it, so the line is found, not the text.
        return page.get_by_role("main").locator(".cell-line__text, .board-card__line").filter(has_text=self.WAIT)

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("path", ["", "/board", "/activity", "/checks"], ids=["list", "board", "activity", "checks"])
    def test_no_page_scrolls_sideways(self, page: Page, live_dashboard_url: str, path: str, width: int) -> None:
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/sprints/{_SPRINT_ID}{path}")
        expect(page.get_by_role("navigation", name="Sprint")).to_be_visible()
        drawn(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    @pytest.mark.parametrize("width", [1440, 390])
    @pytest.mark.parametrize("path", ["", "/board"], ids=["list", "board"])
    def test_a_wait_is_read_whole(
        self, page: Page, live_dashboard_url: str, path: str, width: int
    ) -> None:
        self._open(page, live_dashboard_url, path, width)
        assert self._wait(page).evaluate("el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight + 1")

    @pytest.mark.parametrize("width", [1440, 1360, 1024, 390])
    def test_approve_is_never_cut_off(self, page: Page, live_dashboard_url: str, width: int) -> None:
        self._open(page, live_dashboard_url, "", width)
        assert page.get_by_role("button", name=re.compile("^Approve")).evaluate("""(el) => {
            const box = el.getBoundingClientRect(), group = el.closest("section").getBoundingClientRect();
            return box.right <= group.right && box.right <= window.innerWidth;
        }""")

    def test_the_list_keeps_one_left_edge(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "", 1440)
        edges = page.evaluate("""() => {
            const left = (node) => {
                // Where its first words are, not the box they are in.
                const words = document.createTreeWalker(node, NodeFilter.SHOW_TEXT).nextNode();
                const range = document.createRange();
                range.selectNodeContents(words);
                return Math.round(range.getBoundingClientRect().left - document.querySelector("main").getBoundingClientRect().left);
            };
            const main = document.querySelector("main");
            return [main.querySelector(".tabs__link"), main.querySelector("h2"), main.querySelector("tbody td")].map(left);
        }""")
        # In a block the text stands 18px from the border.
        assert edges == [20, 39, 39]

    def test_the_lists_stand_under_one_another(self, page: Page, live_dashboard_url: str) -> None:
        page.set_viewport_size({"width": 1440, "height": 844})

        def of_each(route) -> None:
            sample = route.fetch().json()["tasks"][0]
            route.fulfill(json={"tasks": [
                {**sample, "id": status, "task_key": f"FOR-{at}", "status": status}
                for at, status in enumerate(["in_progress", "todo", "done", "cancelled"], start=101)
            ]})

        page.route(f"**/api/v1/sprints/{_SPRINT_ID}/tasks", of_each)
        page.goto(f"{live_dashboard_url}/dashboard/sprints/{_SPRINT_ID}")
        expect(page.get_by_role("table", name="Cancelled")).to_be_visible()
        drawn(page)
        # The key, the title and the type begin at the same place in each list.
        edges = page.locator(".task-list").evaluate_all("""(tables) => tables.map((table) =>
            [1, 2, 3].map((at) => Math.round(table.querySelectorAll("tbody tr:first-child > td")[at].getBoundingClientRect().left)))""")
        assert len(edges) == 4
        assert all(each == edges[0] for each in edges), edges

    def test_on_a_phone_what_needs_you_is_over_the_list_and_a_row_ends_with_its_state(
        self, page: Page, live_dashboard_url: str
    ) -> None:
        self._open(page, live_dashboard_url, "", 390)
        needs_you = page.get_by_role("region", name=re.compile("^Needs you")).bounding_box()
        under_way = page.get_by_role("region", name=re.compile("^Under way"))
        assert needs_you["y"] + needs_you["height"] <= under_way.bounding_box()["y"] + 1
        row = under_way.get_by_role("row").filter(has_text=self.WAIT)
        title, state = row.get_by_role("link").bounding_box(), row.get_by_text("Waiting", exact=True).bounding_box()
        assert state["y"] >= title["y"] + title["height"]
        assert state["x"] + state["width"] <= 390 - 16 + 1

    def test_the_order_is_changed_by_the_keyboard(self, page: Page, live_dashboard_url: str) -> None:
        keys = ["FOR-1", "FOR-2", "FOR-3"]

        def tasks(route) -> None:
            answer = route.fetch()
            sample = next(task for task in answer.json()["tasks"] if task["id"] == _TASK_TODO_ID)
            route.fulfill(json={"tasks": [
                {**sample, "id": key, "task_key": key, "title": f"Task {key}", "status": "todo", "waits_for": []} for key in keys
            ]})

        def order(route) -> None:
            key = route.request.url.split("/")[-2]
            at = keys.index(key)
            to = at + {"up": -1, "down": 1}[route.request.post_data_json["direction"]]
            keys[at], keys[to] = keys[to], keys[at]
            route.fulfill(json={"id": key, "todo_order": list(keys)})

        page.route(f"**/api/v1/sprints/{_SPRINT_ID}/tasks", tasks)
        page.route("**/api/v1/tasks/*/order", order)
        page.goto(f"{live_dashboard_url}/dashboard/sprints/{_SPRINT_ID}")
        page.get_by_role("button", name="Change order").focus()
        page.keyboard.press("Enter")
        for _ in range(4):
            page.keyboard.press("Tab")
            if page.evaluate("document.activeElement.getAttribute('aria-label')") == "Move FOR-1 later":
                break
        titles = page.get_by_role("table", name="To do").get_by_role("link")
        page.keyboard.press("Enter")
        expect(titles).to_have_text(["Task FOR-2", "Task FOR-1", "Task FOR-3"])
        # The focus goes with the row, so the same key moves it on; at the end it is on the way back.
        expect(page.get_by_role("button", name="Move FOR-1 later")).to_be_focused()
        page.keyboard.press("Enter")
        expect(titles).to_have_text(["Task FOR-2", "Task FOR-3", "Task FOR-1"])
        expect(page.get_by_role("button", name="Move FOR-1 sooner")).to_be_focused()

    def test_on_a_phone_the_facts_of_an_activity_row_are_one_line(self, page: Page, live_dashboard_url: str) -> None:
        def run(number: int, role: str, outcome: str, seconds: int, cost: float) -> dict:
            return {
                "source": "run", "id": f"run-{role}-{seconds}", "task_id": _TASK_IP_ID, "task_key": "FOR-390",
                "task_title": "The new look: a task's Changes", "who": role,
                "at": f"2026-12-26T2{number}:29:00Z", "role_id": role, "step": "develop" if role == "developer" else "code_review", "status": "completed",
                "outcome": outcome, "duration_ms": seconds * 1000, "cost_usd": cost,
            }

        items = [
            run(3, "code_reviewer", "approve", 383, 2.62),
            run(2, "code_reviewer", "approve", 1544, 12.79),
            run(1, "developer", "done", 3540, 24.18),
            run(0, "code_reviewer", "approve", 42, 0.31),
            run(0, "code_reviewer", "error", 1560, 10.88),
            run(0, "security_reviewer", "approve", 1560, 12.88),
        ]
        page.route(
            f"**/api/v1/sprints/{_SPRINT_ID}/activity**",
            lambda route: route.fulfill(json={"items": items, "total": len(items), "who": ["code_reviewer", "developer"]}),
        )
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/sprints/{_SPRINT_ID}/activity")
        rows = page.get_by_role("main").locator("tbody tr")
        expect(rows).to_have_count(6)
        drawn(page)
        for index, (took, said) in enumerate([
            ("6 min, $2.62", "Code reviewer"), ("25 min, $12.79", "Code reviewer"), ("59 min, $24.18", "Developer"),
            ("42 s, $0.31", "Code reviewer"), ("26 min, $10.88", "Code reviewer"), ("26 min, $12.88", "Security reviewer"),
        ]):
            row = rows.nth(index)
            key, first, last = (
                row.get_by_text("FOR-390", exact=True).bounding_box(), row.get_by_text(took, exact=True).bounding_box(),
                row.get_by_text(said, exact=True).bounding_box(),
            )
            assert abs(key["y"] - last["y"]) < 4 and abs(first["y"] - last["y"]) < 4, (took, key, first, last)
            assert last["x"] + last["width"] <= 390 - 16 + 1
        heights = rows.evaluate_all("rows => rows.map((row) => Math.round(row.getBoundingClientRect().height))")
        assert max(heights) - min(heights) <= 1, heights

    def test_the_board_is_drawn_and_remembers_what_a_person_folds(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "/board", 1440)
        # The board is one block under the tabs, and each column's name is a band's title.
        heading = page.get_by_role("region", name="To do").get_by_role("heading")
        assert heading.evaluate("el => [getComputedStyle(el).fontSize, getComputedStyle(el).fontWeight]") == ["15px", "600"]
        assert page.evaluate("""() => {
            const at = (selector) => document.querySelector(selector).getBoundingClientRect();
            return Math.round(at(".sprint__board").top - at(".tabs").bottom);
        }""") == 20
        develop = page.get_by_role("button", name="Show Develop")
        assert develop.evaluate("el => el.parentElement.getBoundingClientRect().width") == 40
        # By the keyboard, with the ring to be seen, and as it was left on the next visit.
        page.get_by_role("button", name="Fold To do").focus()
        page.keyboard.press("Enter")
        folded = page.get_by_role("button", name="Show To do")
        expect(folded).to_be_visible()
        page.reload()
        expect(folded).to_be_visible()
        page.keyboard.press("Tab")
        folded.focus()
        drawn(page)
        assert folded.evaluate("el => getComputedStyle(el).boxShadow") != "none"
        page.keyboard.press("Enter")
        expect(page.get_by_role("button", name="Fold To do")).to_be_visible()


_NO_ESCAPE = {
    "introduced_by": None, "missed_by": None, "missed_by_words": None, "missing_check": None, "kind": None,
    "is_escape": False, "counted": True, "reason": None, "closed": None, "waits_for": [], "check": None,
}
#: A review's finding: its title is the start of its text, cut at some length.
_LONG_TEXT = (
    "On a phone the sprint's Activity hides the seconds of a duration (.activity-table__seconds is display: none in "
    "frontend/src/styles/activity.css), with no other way to read them in that row, though the README says nothing a "
    "person can see today is lost. The rule is in the shared table, so it is the same on a project's page. LAST WORDS"
)


def _finding(number: int, title: str, **more: object) -> dict:
    return {
        "id": f"f{number}", "project_id": _PROJECT_ID, "finding_key": f"E2E-F{number}", "title": title, "detail": None,
        "severity": "S3", "evidence": None, "path": None, "source": "agent", "reported_by": "agent:developer",
        "found_at": {"task": None, "run_id": None, "commit": None, "reviewed_commit": None}, "came_back_from": None,
        "state": "open", "state_words": "open", "decision": None, "task": None, "duplicate_of": None,
        "decline_reason": None, "decided_by": None, "decided_at": None, "sightings": 0,
        "created_at": "2024-12-24T10:00:00Z", "escape": _NO_ESCAPE, "can_decide": True, **more,
    }


_FINDINGS = [
    _finding(416, "A refund is sent twice when the provider answers late", severity="S1", source="person", reported_by="ana"),
    _finding(431, _LONG_TEXT[:250] + "…", severity="S2", detail=_LONG_TEXT, source="review", reported_by="code_reviewer",
             sightings=12, escape={**_NO_ESCAPE, "introduced_by": "E2E-10", "is_escape": True, "waits_for": ["fix"]}),
    _finding(408, "The fare table is read again for every row"),
    _finding(407, "A ship can be deleted while a sailing still points at it", state="open_again", state_words="open again"),
    _finding(404, "Two spellings of one port are counted as two ports", state="being_fixed", state_words="being fixed",
             decision="accepted"),
    _finding(401, "A name with an apostrophe is refused", state="closed_by_hand", state_words="closed by hand",
             decision="accepted"),
    *(_finding(300 - n, f"Finding number {n} of a long list") for n in range(43)),
    _finding(200, "The last of the page"),
]


def _filed(number: int, title: str, state: str, **more: object) -> dict:
    return {
        "id": f"t{number}", "task_key": f"E2E-{number}", "title": title, "task_type": "feature", "state": state,
        "created_by": "agent:code_reviewer", "source": None, "carried_from": None, "responsible": None,
        "created_at": "2024-12-08T10:00:00Z", **more,
    }


_FILED = [
    _filed(281, "Retry the webhook on a timeout", "filed"),
    _filed(284, "A refund says who asked for it", "filed", created_by="ana"),
    _filed(286, "A note a person keeps is reviewed again after a set time, and is not kept for good", "accepted"),
    _filed(382, "Foreman tells a person when CI fails", "accepted",
           carried_from={"id": "s", "title": "The backlog's remaining work: branches kept current, and the command step"},
           responsible={"login": "ana", "name": "Ana Example"}),
]


def _note(number: int, text: str, state: str = "reported", **more: object) -> dict:
    return {
        "id": f"n{number}", "note_key": f"E2E-N{number}", "project_id": _PROJECT_ID, "text": text, "state": state,
        "about": {"kind": "project", "id": None, "name": None, "worker_name": None},
        "written_by": {"kind": "run", "person": None, "role_id": "developer", "task_key": "E2E-13", "task_id": "t13"},
        "kept_by": None, "kept_at": None, "kept_for": [], "kept_for_all": False, "reported_wrong": None,
        "discarded": None, "finding": None, "ends_at": None, "given_to": {"count": 2, "last": None},
        "created_at": "2024-12-24T10:00:00Z", **more,
    }


_NOTES = [
    _note(1, "When Codex says its window is spent, wait for the time it names", "reported_wrong",
          about={"kind": "backend", "id": "codex", "name": "codex", "worker_name": None},
          reported_wrong={"reason": "It resets when Codex says", "role_id": "code_reviewer"}),
    _note(2, "When the staging server answers 503 for the first minute after a deploy, wait and ask it again: it is "
             "still loading its data, and a restart makes it start over"),
    _note(3, "When you change the schema, run the migration on a copy first", "kept", kept_by="ana",
          kept_at="2024-12-25T10:00:00Z"),
    _note(4, "When a test needs the clock, freeze it", "kept", kept_by="ana", kept_at="2024-12-25T10:00:00Z"),
    _note(5, "No longer so", "discarded", discarded={"by": "ana", "reason": "It was fixed", "at": None}),
]


class TestBacklogFindingsAndNotes:
    """The Backlog's two tabs with the opened one beside the list, and Settings' Notes (docs/design/look/06, 19, 21)."""

    _PLACES = {"findings": "findings", "backlog": "backlog", "notes": "settings/notes"}

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    def _open(self, page: Page, url: str, tab: str, width: int, height: int = 900, query: str = "") -> None:
        api = f"**/api/v1/projects/{_PROJECT_ID}"
        page.route(f"{api}/findings?**", lambda route: route.fulfill(json={
            "project_id": _PROJECT_ID, "counts": {"open": 260}, "to_decide": {"first": 2, "later": 256},
            "findings": _FINDINGS, "total": 260, "can_decide": True}))
        page.route(f"{api}/findings/*", lambda route: route.fulfill(
            json=next(each for each in _FINDINGS if route.request.url.endswith("/" + each["finding_key"]))))
        page.route(f"{api}/backlog?**", lambda route: route.fulfill(json={
            "project_id": _PROJECT_ID, "triage": "auto", "foreman": {"starts": True, "limit": 5, "started": 1, "ready": 0},
            "counts": {"filed": 2, "accepted": 2, "declined": 0}, "tasks": _FILED, "total": 4}))
        page.route(f"{api}/sprints?**", lambda route: route.fulfill(json={"total": 1, "sprints": [
            {"id": "s", "status": "active", "title": "Foreman left alone overnight: what went wrong in use, fixed, and the server run as a service"}]}))
        page.route(f"{api}/notes", lambda route: route.fulfill(json={
            "project_id": _PROJECT_ID, "notes": _NOTES, "waiting_for_a_person": 2, "can_decide": True}))
        page.route(f"{api}/settings", lambda route: route.fulfill(json={
            "effective": {"notes": True, "note_acceptance": "reported", "max_notes_per_step": 8}}))
        page.set_viewport_size({"width": width, "height": height})
        page.goto(f"{url}/dashboard/projects/{_PROJECT_ID}/{self._PLACES[tab]}{query}")
        first = {"findings": "E2E-F416", "backlog": "E2E-281", "notes": "E2E-N1"}[tab]
        if query and width == 390:
            first = query.partition("=")[2]
        shown = page.get_by_role("main").get_by_text(first, exact=True).filter(visible=True)
        expect(shown.first).to_be_visible()
        drawn(page)

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("tab, query", [
        ("backlog", ""), ("backlog", "?task=E2E-382"), ("findings", ""), ("findings", "?finding=E2E-F431"), ("notes", "")])
    def test_nothing_is_wider_than_the_page_or_cut_off(
        self, page: Page, live_dashboard_url: str, tab: str, query: str, width: int
    ) -> None:
        self._open(page, live_dashboard_url, tab, width, query=query)
        if tab != "notes" and not (query and width == 390):
            # With a selection its line is at its fullest.
            page.get_by_role("main").get_by_role("checkbox").nth(1).check()
        drawn(page)
        assert page.evaluate("""() => {
            const main = document.querySelector("main"), out = [];
            if (document.documentElement.scrollWidth > window.innerWidth || main.scrollWidth > main.clientWidth) out.push("page");
            for (const box of main.querySelectorAll(".table-scroll, .with-details__aside")) if (box.scrollWidth > box.clientWidth) out.push(box.className);
            for (const each of main.querySelectorAll("button, select, input, a")) {
                const at = each.getBoundingClientRect();
                if (at.width && (at.right > window.innerWidth - 12 || at.left < 0)) out.push(each.outerHTML.slice(0, 120));
            }
            // A title is cut only where the rest of its row has no room to give.
            const wide = (cell) => { const words = document.createRange(); words.selectNodeContents(cell); return words.getBoundingClientRect().width; };
            for (const row of main.querySelectorAll("tbody > tr")) {
                const title = row.querySelector(".cell-line > a");
                if (!title || title.scrollWidth <= title.clientWidth) continue;
                const spare = [...row.cells].filter((cell) => !cell.contains(title) && cell.offsetWidth)
                    .reduce((sum, cell) => sum + Math.max(0, cell.getBoundingClientRect().width - wide(cell)), 0);
                if (spare > 80) out.push(`${Math.round(spare)}px beside: ${title.textContent.slice(0, 40)}`);
            }
            return out;
        }""") == []

    @pytest.mark.parametrize("width", [1920, 1440])
    @pytest.mark.parametrize("tab, tables", [("backlog", ["To accept", "Backlog"]), ("notes", ["Notes to decide", "Kept notes"])])
    def test_no_value_stands_far_from_the_one_before_it(
        self, page: Page, live_dashboard_url: str, tab: str, tables: list[str], width: int
    ) -> None:
        self._open(page, live_dashboard_url, tab, width)
        # docs/design/look/README.md: 320px at most, but before what is aligned to the row's end.
        for table in tables:
            gaps = page.get_by_role("table", name=table).evaluate("""(table) => [...table.tBodies[0].rows].flatMap((row) => {
                const words = [...row.cells].map((cell) => {
                    const range = document.createRange();
                    range.selectNodeContents(cell);
                    const boxes = [...range.getClientRects()].filter((box) => box.width);
                    return [Math.min(...boxes.map((box) => box.left)), Math.max(...boxes.map((box) => box.right))];
                });
                // A kept note ends with who and when, together at the row's end (21-notes.html), and so does a task of the Backlog.
                const end = words.length - ({ "Kept notes": 3, Backlog: 2 }[table.caption.textContent] ?? 1);
                return words.slice(1, end).map((at, n) => Math.round(at[0] - words[n][1]));
            })""")
            assert gaps and max(gaps) <= 320, (table, gaps)

    @pytest.mark.parametrize("width", [1920, 1440, 1024])
    @pytest.mark.parametrize("tab, table", [("notes", "Kept notes"), ("backlog", "Backlog")])
    def test_a_row_ends_with_who_and_when(self, page: Page, live_dashboard_url: str, tab: str, table: str, width: int) -> None:
        self._open(page, live_dashboard_url, tab, width)
        assert page.get_by_role("table", name=table).evaluate("""(table) => [...table.tBodies[0].rows].every((row) => {
            const at = (cell) => { const words = document.createRange(); words.selectNodeContents(cell); return words.getBoundingClientRect(); };
            const [who, when] = [...row.cells].slice(-2).map(at), end = row.getBoundingClientRect().right;
            return end - when.right <= 25 && when.left - who.right <= 120 && when.left > who.right;
        })""")

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    def test_the_plan_menu_of_the_opened_task_is_whole(self, page: Page, live_dashboard_url: str, width: int) -> None:
        self._open(page, live_dashboard_url, "backlog", width, query="?task=E2E-382")
        opened = page.get_by_role("complementary", name="The opened task")
        opened.get_by_role("button", name=re.compile("^Plan ")).click()
        items = page.get_by_role("menu").get_by_role("menuitem")
        expect(items).to_have_count(2)
        drawn(page)
        # Each is on top from its first letter to its last, not cut at the column's edge.
        assert items.evaluate_all("""(items) => items.every((item) => {
            const box = item.getBoundingClientRect(), y = box.top + box.height / 2;
            return box.left >= 0 && box.right <= innerWidth && [box.left + 4, box.left + box.width / 2, box.right - 4]
                .every((x) => item.contains(document.elementFromPoint(x, y)));
        })""")
        label = items.first.locator(".menu__label")
        assert label.evaluate("el => el.scrollWidth <= el.clientWidth || getComputedStyle(el).display === 'inline'")
        items.last.click()
        expect(page.get_by_role("dialog")).to_be_visible()

    @pytest.mark.parametrize("tab", ["backlog", "findings", "notes"])
    def test_one_left_edge(self, page: Page, live_dashboard_url: str, tab: str) -> None:
        self._open(page, live_dashboard_url, tab, 1440)
        row = "tbody td" if tab == "notes" else "tbody .checkbox"
        assert page.evaluate("""(row) => {
            const main = document.querySelector("main"), start = main.getBoundingClientRect().left;
            const seen = [".tabs__link", ".control-line > :first-child", ".section-heading__title", row, "thead .checkbox"];
            return [...new Set(seen.map((each) => main.querySelector(each)).filter(Boolean)
                .map((each) => Math.round(each.getBoundingClientRect().left - start)))];
        }""", row) == [20, 39]
        # Select all stands level with its box.
        assert page.evaluate("""() => [...document.querySelectorAll(".select-all")].filter((label) => {
            const words = document.createRange();
            words.selectNode(label.firstChild);
            const middle = (box) => box.top + box.height / 2;
            return Math.abs(middle(words.getBoundingClientRect()) - middle(label.querySelector("input").getBoundingClientRect())) > 1;
        }).length""") == 0

    @pytest.mark.parametrize("width", [1440, 1024, 390])
    def test_a_finding_is_a_short_row_that_opens_beside_the_list_or_as_a_page_of_its_own(
        self, page: Page, live_dashboard_url: str, width: int
    ) -> None:
        self._open(page, live_dashboard_url, "findings", width)
        title = page.get_by_role("link", name=re.compile("^On a phone the sprint's Activity"))
        # A title goes on on a second line before it is cut, and beside a side bar or on a narrow page on two more.
        lines = 4 if width == 1024 else 2
        assert 20 < title.bounding_box()["height"] <= 20 * lines
        rows = page.locator(".findings__table > tbody > tr").evaluate_all(
            "(rows) => Math.max(...rows.map((row) => row.getBoundingClientRect().height))")
        assert rows <= 20 * lines + (14 if width > 390 else 38)
        words = page.get_by_text(re.compile("LAST WORDS$"))
        opened = page.get_by_role("complementary", name="The opened finding")
        title.focus()
        drawn(page)
        assert title.evaluate("el => getComputedStyle(el).boxShadow") != "none"
        page.keyboard.press("Enter")
        expect(opened).to_be_focused()
        expect(words).to_have_count(1)
        expect(page).to_have_url(re.compile(r"/findings\?finding=E2E-F431$"))
        searchbox = page.get_by_role("searchbox", name="Filter findings")
        if width == 390:
            expect(title).to_be_hidden()
            expect(searchbox).to_be_hidden()
            page.get_by_role("button", name="Findings").click()
        else:
            # Beside the list, from the same line, a block's distance from it and from the window.
            drawn(page)
            assert page.evaluate("""() => {
                const at = (selector) => document.querySelector(selector).getBoundingClientRect();
                const list = at(".with-details__main"), aside = at(".with-details__aside");
                return [aside.left - list.right, aside.top - list.top, innerWidth - aside.right].map(Math.round);
            }""") == [20, 0, 20]
            expect(searchbox).to_be_visible()
            page.keyboard.press("Escape")
        expect(opened).to_have_count(0)
        expect(title).to_be_focused()
        expect(page).to_have_url(re.compile("/findings$"))
        # The way back closes it too.
        title.click()
        expect(opened).to_be_visible()
        page.go_back()
        expect(opened).to_have_count(0)
        expect(title).to_be_visible()

    def test_what_is_opened_stays_in_the_window_as_the_list_scrolls(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "findings", 1440)
        last = page.get_by_role("link", name="The last of the page")
        last.scroll_into_view_if_needed()
        drawn(page)
        read = page.evaluate("scrollY")
        assert read > 0
        last.click()
        opened = page.get_by_role("complementary", name="The opened finding")
        expect(opened.get_by_text("E2E-F200", exact=True)).to_be_in_viewport()
        expect(opened.get_by_role("button", name="Accept E2E-F200")).to_be_in_viewport()
        drawn(page)
        assert page.evaluate("scrollY") == read

    def test_a_phone_goes_back_to_where_the_list_was_read_to(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "findings", 390, 844)
        last = page.get_by_role("link", name="The last of the page")
        last.scroll_into_view_if_needed()
        drawn(page)
        last.click()
        expect(page.get_by_role("heading", name="E2E-F200")).to_be_in_viewport()
        page.get_by_role("button", name="Findings").click()
        expect(last).to_be_in_viewport()

    def test_a_finding_is_decided_with_the_keyboard_alone(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "findings", 1440)
        sent = []
        base = f"**/api/v1/projects/{_PROJECT_ID}/findings"

        def accept(route) -> None:
            sent.append(route.request.post_data_json)
            route.fulfill(json={"task": {"id": "t9", "task_key": "E2E-9", "title": "Fix"}, "findings": [], "notes": []})

        page.route(f"{base}/accept", accept)
        opened = page.get_by_role("complementary", name="The opened finding")
        page.get_by_role("link", name="The fare table is read again for every row").focus()
        page.keyboard.press("Enter")
        expect(opened).to_be_focused()
        for name in ("Close", "Accept E2E-F408", "Decline E2E-F408", "Actions for E2E-F408"):
            page.keyboard.press("Tab")
            expect(opened.get_by_role("button", name=name)).to_be_focused()
        page.keyboard.press("Enter")
        menu = page.get_by_role("menu")
        expect(menu.get_by_role("menuitem")).to_have_text(["Correct severity", "Mark duplicate", "Set escape"])
        drawn(page)
        assert menu.evaluate("""(el) => {
            const box = el.getBoundingClientRect();
            const seen = (x, y) => el.contains(document.elementFromPoint(x, y));
            return seen(box.left + 12, box.top + 12) && seen(box.right - 12, box.bottom - 12);
        }""")
        # Escape closes the menu, not what is under it.
        page.keyboard.press("Escape")
        expect(menu).to_have_count(0)
        expect(opened.get_by_role("button", name="Actions for E2E-F408")).to_be_focused()
        page.keyboard.press("Shift+Tab")
        page.keyboard.press("Shift+Tab")
        page.keyboard.press("Enter")
        dialog = page.get_by_role("dialog", name="Accept E2E-F408")
        expect(dialog.get_by_label("Task title (optional)")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.get_by_text("Accepted 1 finding into E2E-9.")).to_be_visible()
        assert sent == [{"findings": ["f408"]}]
        # Several at once, picked with Space.
        for number in (408, 407):
            page.get_by_role("checkbox", name=re.compile(f"^Select: E2E-F{number}")).focus()
            page.keyboard.press("Space")
        page.get_by_role("button", name="Accept as one task").focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("dialog", name="Accept 2 findings")).to_be_visible()
        page.keyboard.press("Enter")
        expect(page.get_by_text("Accepted 2 findings into E2E-9.")).to_be_visible()
        assert sent[1] == {"findings": ["f408", "f407"]}

    def test_the_other_decisions_and_planning_with_the_keyboard_alone(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "findings", 1440, query="?finding=E2E-F408")
        sent = []
        base = f"**/api/v1/projects/{_PROJECT_ID}"

        def take(route) -> None:
            sent.append((route.request.url.split(f"{_PROJECT_ID}/")[1], route.request.post_data_json))
            route.fulfill(json={"finding": _FINDINGS[2], "tasks": [], "notes": []})

        for action in ("findings/*/decline", "findings/*/duplicate", "findings/*/severity", "findings/*/undo", "backlog/plan"):
            page.route(f"{base}/{action}", take)
        opened = page.get_by_role("complementary", name="The opened finding")

        def press(name: str, *keys: str) -> None:
            page.get_by_role("button", name=name, exact=True).focus()
            for key in keys:
                page.keyboard.press(key)

        press("Actions for E2E-F408", "Enter", "Enter")
        dialog = page.get_by_role("dialog", name="Correct severity of E2E-F408")
        expect(dialog.get_by_role("combobox")).to_be_focused()
        page.keyboard.press("ArrowUp")
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        page.keyboard.press("Enter")
        expect(dialog).to_have_count(0)
        press("Actions for E2E-F408", "Enter", "ArrowDown", "Enter")
        dialog = page.get_by_role("dialog", name="Mark E2E-F408 duplicate")
        expect(dialog.get_by_label("Duplicate of")).to_be_focused()
        page.keyboard.type("E2E-F407")
        page.keyboard.press("Enter")
        expect(dialog).to_have_count(0)
        press("Decline E2E-F408", "Enter")
        dialog = page.get_by_role("dialog", name="Decline E2E-F408")
        expect(dialog.get_by_label("Why it is declined")).to_be_focused()
        page.keyboard.type("Not so")
        dialog.get_by_role("button", name="Decline finding").focus()
        page.keyboard.press("Enter")
        expect(dialog).to_have_count(0)
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}/findings?state=all&finding=E2E-F404")
        expect(opened).to_be_visible()
        press("Undo decision on E2E-F404", "Enter")
        expect(page.get_by_text("Undid decision on E2E-F404.")).to_be_visible()
        self._open(page, live_dashboard_url, "backlog", 1440)
        page.get_by_role("checkbox", name=re.compile("^Select: A note a person keeps")).focus()
        page.keyboard.press("Space")
        press("Plan into a sprint", "Enter", "Enter")
        expect(page.get_by_role("menu")).to_have_count(0)
        drawn(page)
        assert sent == [
            ("findings/f408/severity", {"severity": "S2"}), ("findings/f408/duplicate", {"of": "E2E-F407"}),
            ("findings/f408/decline", {"reason": "Not so"}), ("findings/f404/undo", {}),
            ("backlog/plan", {"task_ids": ["t286"], "sprint_id": "s"}),
        ]

    def test_the_old_address_of_the_notes_leads_to_their_tab(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "notes", 1440)
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}/notes?note=E2E-N3")
        expect(page).to_have_url(re.compile(r"/settings/notes\?note=E2E-N3$"))
        expect(page.locator("[data-place=n3]")).to_be_focused()

    @pytest.mark.parametrize("tab, query, actions", [
        ("backlog", "", "td .row-buttons"), ("findings", "?finding=E2E-F408", ".opened__buttons"), ("notes", "", "td .row-buttons")])
    def test_a_finger_reaches_every_action(
        self, browser, live_dashboard_url: str, tab: str, query: str, actions: str
    ) -> None:
        context = browser.new_context(has_touch=True, is_mobile=True, viewport={"width": 390, "height": 844})
        try:
            follow(context)
            page = context.new_page()
            self._open(page, live_dashboard_url, tab, 390, 844, query)
            found = page.locator(actions)
            assert found.count() >= 1
            assert set(found.evaluate_all("(all) => all.map((each) => getComputedStyle(each).opacity)")) == {"1"}
        finally:
            context.close()


_TOKENS = [
    {"id": name, "name": name, "project_id": _PROJECT_ID, "project_name": "E2E Test Project", "scopes": ["intake"],
     "created_at": "2026-10-25T08:00:00Z", "last_used_at": "2026-12-24T08:00:00Z", "active": active,
     "revoked_at": None if active else "2026-12-24T09:00:00Z", "responsible": {"name": "Ana Example", "login": "ana"}}
    for name, active in (("pagerduty", True), ("old-ci", False))
]
_WORKERS = [
    {"id": f"w-{name}", "name": name, "labels": ["windows", "cad"], "project_ids": [_PROJECT_ID], "enrolled": True,
     "created_at": "2026-12-01T08:00:00Z", "enrolled_at": "2026-12-01T08:00:00Z", "last_seen_at": "2026-12-24T08:00:00Z",
     "revoked_at": None, "self_update": None, "resources": [{"name": "gpu", "decided_by": "foreman", "holders": 2}],
     "step": {"id": "s", "project_id": _PROJECT_ID, "task_id": _TASK_IP_ID, "instance_id": None, "sprint_id": None,
              "sprint_title": None, "step": "develop", "task_key": "E2E-2", "task_title": "Build", "backend": "codex",
              "acquired_at": "2026-12-24T07:00:00Z"}}
    for name in ("box", "a-worker-on-the-machine-by-the-window")
]


class TestSettingsWorkflowsAndMachines:
    """Settings, workflows, roles, people, machines and resources (docs/design/look/07, 12 and 13)."""

    _PROJECT = f"/dashboard/projects/{_PROJECT_ID}"
    PAGES = {
        "general": f"{_PROJECT}/settings",
        "workflow": f"{_PROJECT}/settings/workflow",
        "roles": f"{_PROJECT}/settings/roles",
        "members": f"{_PROJECT}/settings/people",
        "a project's resources": f"{_PROJECT}/resources",
        "its waits": f"/dashboard/machines/resources?project={_PROJECT_ID}&tab=waits",
        "its merge": f"/dashboard/machines/resources/merge?project={_PROJECT_ID}",
        "definitions": "/dashboard/roles-and-workflows",
        "people": "/dashboard/people",
        "workspace": "/dashboard/settings",
        "resources": "/dashboard/machines",
        "shared resources": "/dashboard/machines/resources",
        "a worker": "/dashboard/machines/workers/box",
    }

    @staticmethod
    def _open(page: Page, url: str, where: str, width: int) -> None:
        page.route("**/api/v1/tokens", lambda route: route.fulfill(json={"tokens": _TOKENS, "scopes": ["intake"]}))
        page.route("**/api/v1/workers", lambda route: route.fulfill(json={"workers": _WORKERS}))
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(url + where)
        # An empty list is a sentence on the page.
        expect(page.get_by_role("main").locator(".section, p").first).to_be_visible()
        drawn(page)

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("where", PAGES.values(), ids=PAGES.keys())
    def test_nothing_is_wider_than_the_page_or_cut_off(
        self, page: Page, live_dashboard_url: str, where: str, width: int
    ) -> None:
        self._open(page, live_dashboard_url, where, width)
        assert page.evaluate("""() => {
            const main = document.querySelector("main"), out = [];
            if (document.documentElement.scrollWidth > window.innerWidth || main.scrollWidth > main.clientWidth) out.push("page");
            for (const box of main.querySelectorAll(".table-scroll"))
                if (box.scrollWidth > box.clientWidth) out.push("table " + box.querySelector("caption").textContent);
            for (const each of main.querySelectorAll("button, select, input, a")) {
                const at = each.getBoundingClientRect(), box = each.closest(".table-scroll");
                if (box && box.scrollWidth > box.clientWidth) continue;
                if (at.width && (at.right > window.innerWidth - 12 || at.left < 0)) out.push(each.outerHTML.slice(0, 120));
            }
            return out;
        }""") == []

    @pytest.mark.parametrize("where", PAGES.values(), ids=PAGES.keys())
    def test_no_cell_s_text_runs_into_the_next_one(self, page: Page, live_dashboard_url: str, where: str) -> None:
        """A long workflow name was printed over its Steps: the column was limited, its text could not wrap."""
        for width in (1920, 1440, 1024):
            self._open(page, live_dashboard_url, where, width)
            assert page.evaluate("""() => {
                const out = [];
                for (const cell of document.querySelectorAll("main tbody td, main tbody th")) {
                    if (cell.closest(".table__detail-row")) continue;
                    const words = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT), box = cell.getBoundingClientRect();
                    while (words.nextNode()) {
                        const range = document.createRange();
                        range.selectNodeContents(words.currentNode);
                        let right = range.getBoundingClientRect().right;
                        // What an ellipsis or a hidden part cuts is not seen past its edge.
                        for (let at = words.currentNode.parentElement; at !== cell; at = at.parentElement)
                            if (getComputedStyle(at).overflowX !== "visible") right = Math.min(right, at.getBoundingClientRect().right);
                        if (getComputedStyle(cell).overflowX === "visible" && right > box.right + 1)
                            out.push(`${words.currentNode.textContent.trim().slice(0, 40)} by ${Math.round(right - box.right)}`);
                    }
                }
                return out;
            }""") == [], width

    @pytest.mark.parametrize("where", PAGES.values(), ids=PAGES.keys())
    def test_one_left_edge(self, page: Page, live_dashboard_url: str, where: str) -> None:
        self._open(page, live_dashboard_url, where, 1440)
        assert page.evaluate("""() => {
            const main = document.querySelector("main"), start = main.getBoundingClientRect().left;
            const seen = [...main.querySelectorAll(".tabs")].map((tabs) => tabs.querySelector(".tabs__link"));
            // The details column and the second column of the settings have an edge of their own.
            const apart = "aside, .settings-columns__column + .settings-columns__column";
            for (const each of main.querySelectorAll(".section-heading__title")) if (!each.closest(apart)) seen.push(each);
            for (const table of main.querySelectorAll(".section > .table-scroll table, .resources table, .machines-tab table"))
                seen.push(table.querySelector("th"), table.querySelector("tbody td"));
            const textAt = (each) => {
                const words = document.createRange();
                words.selectNodeContents(document.createTreeWalker(each, NodeFilter.SHOW_TEXT).nextNode());
                return Math.round(words.getBoundingClientRect().left - start);
            };
            return [...new Set(seen.filter(Boolean).map(textAt))].filter((at) => at !== 20 && at !== 39);
        }""") == []

    @pytest.mark.parametrize("where", PAGES.values(), ids=PAGES.keys())
    def test_no_value_is_far_from_the_one_it_belongs_to(self, page: Page, live_dashboard_url: str, where: str) -> None:
        """At 1920 a column is not more than 330px after the widest text before it, but for what stands at the row's end."""
        self._open(page, live_dashboard_url, where, 1920)
        assert page.evaluate("""() => {
            const out = [];
            const right = (cell) => {
                const range = document.createRange();
                range.selectNodeContents(cell);
                return range.getBoundingClientRect().right;
            };
            for (const table of document.querySelectorAll("main .table")) {
                const rows = [...table.querySelectorAll(":scope > tbody > tr:not(.table__detail-row)")].map((row) => [...row.cells]);
                const heads = [...table.querySelectorAll(":scope > thead th")];
                heads.forEach((head, at) => {
                    if (!at || at === heads.length - 1) return;
                    const before = [heads[at - 1], ...rows.map((cells) => cells[at - 1])].filter((cell) => cell?.textContent.trim());
                    const gap = head.getBoundingClientRect().left - Math.max(...before.map(right));
                    if (before.length && gap > 330) out.push(`${head.textContent} by ${Math.round(gap)}`);
                });
            }
            return out;
        }""") == []

    def test_a_project_s_old_resources_address_leads_to_the_workspace_s(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, self.PAGES["a project's resources"], 1440)
        expect(page).to_have_url(f"{live_dashboard_url}/dashboard/machines/resources?project={_PROJECT_ID}")
        expect(page.get_by_label("Project", exact=True)).to_have_value(_PROJECT_ID)
        page.get_by_role("table", name="Resources").get_by_role("link", name="Merge").click()
        expect(page).to_have_url(f"{live_dashboard_url}/dashboard/machines/resources/merge?project={_PROJECT_ID}")
        expect(page.get_by_role("button", name="Write a note")).to_be_visible()

    @pytest.mark.parametrize(("width", "names", "fields"), [
        (1920, [39, 873], [225, 1059]),
        (1440, [39, 633], [225, 819]),
        (1024, [39, 425], [163, 225, 549]),
    ])
    def test_the_fields_of_every_group_are_in_two_columns(
        self, page: Page, live_dashboard_url: str, width: int, names: list[int], fields: list[int]
    ) -> None:
        self._open(page, live_dashboard_url, self.PAGES["general"], width)
        edges = page.evaluate("""() => {
            const left = (each) => Math.round(each.getBoundingClientRect().left - document.querySelector("main").getBoundingClientRect().left);
            const all = (which) => [...new Set([...document.querySelectorAll(which)].map(left))].sort((one, other) => one - other);
            return { names: all(".setting-row__label"), fields: all(".setting-row__control > :is(select, input, .unit-input)") };
        }""")
        assert edges == {"names": names, "fields": fields}
        # The unit stands at the field's end, and is not a part of what was typed.
        limit = page.get_by_label("Time per task")
        limit.fill("40")
        expect(limit).to_have_value("40")
        unit = page.locator(".unit-input", has=limit).locator(".unit-input__unit")
        expect(unit).to_have_text("minutes")
        drawn(page)
        assert unit.evaluate("(el) => el.scrollWidth <= el.clientWidth")

    def test_an_unsaved_change_is_asked_about_and_can_be_kept(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, self.PAGES["general"], 1440)
        save = page.get_by_role("button", name="Save changes")
        expect(save).to_be_disabled()
        page.get_by_label("Attempts at one step").fill("7")
        expect(save).to_be_enabled()
        page.get_by_role("link", name="Workflow", exact=True).click()
        asked = page.get_by_role("dialog", name="Discard unsaved settings?")
        expect(asked).to_be_visible()
        asked.get_by_role("button", name="Keep editing").click()
        expect(page.get_by_label("Attempts at one step")).to_have_value("7")

    @pytest.mark.parametrize("width", [390, 360])
    def test_on_a_phone_an_opened_workflow_is_as_wide_as_the_screen(
        self, page: Page, live_dashboard_url: str, width: int
    ) -> None:
        """FOR-F303: the opened row was wider than the screen, its drawing and steps out of view."""
        self._open(page, live_dashboard_url, self.PAGES["definitions"], width)
        opens = page.get_by_role("button", name=re.compile("steps of Standard Development$"))
        opens.focus()
        page.keyboard.press("Enter")
        drawing = page.get_by_role("img", name=re.compile("^The workflow development"))
        expect(drawing).to_be_visible()
        drawn(page)
        assert page.evaluate("""() => {
            const out = [], row = document.querySelector(".table__detail-row");
            const frame = row.querySelector(".wf-drawing__frame");
            const inside = (each) => { const at = each.getBoundingClientRect(); return at.left >= 15 && at.right <= innerWidth - 15; };
            if (document.documentElement.scrollWidth > innerWidth) out.push("page");
            if (!inside(frame)) out.push("drawing");
            if (frame.scrollWidth <= frame.clientWidth) out.push("the drawing does not scroll in its frame");
            for (const box of document.querySelectorAll(".table-scroll")) if (box.scrollWidth > box.clientWidth) out.push("table");
            for (const cell of row.querySelectorAll(".wf-steps tbody td")) if (cell.getBoundingClientRect().width && !inside(cell)) out.push(cell.textContent);
            return out;
        }""") == []
        # The keyboard brings the rest of the drawing into view.
        page.get_by_role("region", name=re.compile("which scrolls sideways$")).focus()
        page.keyboard.press("ArrowRight")
        page.wait_for_function("document.querySelector('.wf-drawing__frame').scrollLeft > 0")

    @pytest.mark.parametrize("width", [1440, 1280])
    @pytest.mark.parametrize(
        "name", ["Standard Development", "Planned Development", "Development with Security Review", "Tiered Development Review"]
    )
    def test_an_opened_workflow_does_not_widen_the_list(
        self, page: Page, live_dashboard_url: str, name: str, width: int
    ) -> None:
        """A wide drawing scrolls in its own frame: Used by and Edit stay in view on a desktop."""
        self._open(page, live_dashboard_url, self.PAGES["definitions"], width)
        page.get_by_role("button", name=re.compile(f"steps of {name}$")).click()
        expect(page.get_by_role("img", name=re.compile("^The workflow development"))).to_be_visible()
        drawn(page)
        seen = page.evaluate("""() => {
            const row = document.querySelector(".table__detail-row"), list = row.closest(".table-scroll");
            const frame = row.querySelector(".wf-drawing__frame"), drawing = frame.querySelector("svg");
            const end = document.querySelector("main").getBoundingClientRect().left + document.querySelector("main").clientWidth;
            const out = (each) => each.getBoundingClientRect().right > end;
            const used = [...list.querySelectorAll("th")].find((each) => each.textContent === "Used by");
            const edits = [...list.querySelectorAll("button")].filter((each) => each.textContent.startsWith("Edit"));
            return {
                wider: [...row.querySelectorAll(".table-scroll"), list].filter((box) => box.scrollWidth > box.clientWidth).length,
                out: [used, frame, ...edits].filter(out).length,
                edits: edits.length > 0,
                fits: drawing.getBoundingClientRect().width <= frame.clientWidth,
                scrolls: frame.scrollWidth > frame.clientWidth,
            };
        }""")
        assert (seen["wider"], seen["out"], seen["edits"]) == (0, 0, True)
        assert seen["scrolls"] is not seen["fits"]
        if name == "Planned Development":
            assert seen["scrolls"]
            page.get_by_role("region", name=re.compile("which scrolls sideways$")).focus()
            page.keyboard.press("ArrowRight")
            page.wait_for_function("document.querySelector('.wf-drawing__frame').scrollLeft > 0")

    def test_no_words_of_a_drawing_are_printed_over_a_line(self, page: Page, live_dashboard_url: str) -> None:
        """FOR-F304, with the letters the browser draws: "failed" stood over the line beside it."""
        self._open(page, live_dashboard_url, self.PAGES["definitions"], 1440)
        page.get_by_role("button", name=re.compile("steps of A sprint: its tasks, the tests")).click()
        expect(page.get_by_role("img", name=re.compile("^The workflow sprint_checked"))).to_be_visible()
        drawn(page)
        assert page.evaluate("""() => {
            const svg = document.querySelector(".wf-drawing__svg"), over = [];
            const lines = [...svg.querySelectorAll(".wf-edge__line")];
            for (const words of svg.querySelectorAll(".wf-edge__label")) {
                const box = words.getBBox();
                const hit = lines.filter((line) => {
                    for (let at = 0; at <= line.getTotalLength(); at += 2) {
                        const point = line.getPointAtLength(at);
                        if (point.x > box.x && point.x < box.x + box.width && point.y > box.y && point.y < box.y + box.height) return true;
                    }
                    return false;
                });
                // Words in the middle of their own line cut it; no other line may be there.
                if (hit.length > (words.getAttribute("text-anchor") === "middle" ? 1 : 0)) over.push(words.textContent);
            }
            return over;
        }""") == []

    def test_a_phones_row_opens_to_what_it_has_no_room_for(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, self.PAGES["definitions"], 390)
        role = page.get_by_role("table", name="Roles").get_by_role("row").filter(has_text="Developer").first
        assert role.bounding_box()["height"] <= 84
        opens = page.get_by_role("button", name="More of Developer")
        opens.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_text("Ends with", exact=True).last).to_be_visible()
        expect(opens).to_be_focused()
        drawn(page)
        assert opens.evaluate("el => getComputedStyle(el).boxShadow") != "none"


class TestATasksPages:
    """A task's five tabs as drawn (docs/design/look/04, 05, 14, 15 and 16), in the whole width and beside the Agent side bar."""

    COMMAND = "./venv/bin/python -m pytest " + " ".join(f"tests/test_part_{number}.py" for number in range(1, 30))
    TABS = ["", "/timeline", "/changes", "/checks", "/activity"]

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    def _open(self, page: Page, url: str, tab: str, width: int) -> None:
        def as_filed(route) -> None:
            answer = route.fetch()
            filed = {
                "description": "It should say how long. " * 60,
                "acceptance_criteria": "\n".join(f"- Criterion {number} holds" for number in range(1, 6)),
            }
            route.fulfill(response=answer, json={**answer.json(), **filed})

        def with_a_long_command(route) -> None:
            answer = route.fetch()
            sha = "b232eb1aa0c0ffee"
            review = {
                "kind": "code", "decision": "approve", "model": None, "role_id": "code_reviewer", "duration_seconds": 112,
                "commit": sha, "run_id": "r", "current": True,
                "summary": f"Test results that no exit status confirms: `{self.COMMAND}`: it ran piped into another command.",
            }
            route.fulfill(response=answer, json={**answer.json(), "claims": {"reviews": [review], "criteria": []}})

        page.route(f"**/api/v1/tasks/{_TASK_BLOCKED_ID}", as_filed)
        page.route(f"**/api/v1/tasks/{_TASK_BLOCKED_ID}/checks", with_a_long_command)
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{url}/dashboard/tasks/{_TASK_BLOCKED_ID}{tab}")
        expect(page.get_by_role("navigation", name="Task")).to_be_visible()
        drawn(page)

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("tab", TABS, ids=["overview", "timeline", "changes", "checks", "activity"])
    def test_no_page_scrolls_sideways(self, page: Page, live_dashboard_url: str, tab: str, width: int) -> None:
        self._open(page, live_dashboard_url, tab, width)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    # 1200 is the narrowest window where the side bar stands beside the page with the left bar shown.
    @pytest.mark.parametrize("width", [1440, 1200])
    @pytest.mark.parametrize("tab", TABS, ids=["overview", "timeline", "changes", "checks", "activity"])
    def test_nothing_is_cut_off_beside_the_agent_side_bar(
        self, page: Page, live_dashboard_url: str, tab: str, width: int
    ) -> None:
        self._open(page, live_dashboard_url, tab, width)
        page.get_by_role("button", name="Agent", exact=True).click()
        expect(page.locator(".manager-slot")).to_be_visible()
        # It slides in, from past the window's edge.
        drawn(page)
        seen = page.evaluate("""() => {
            const main = document.querySelector("main"), beside = document.querySelector(".manager-slot").getBoundingClientRect();
            return {
                sideways: document.documentElement.scrollWidth > window.innerWidth,
                beside: main.getBoundingClientRect().right <= beside.left + 0.5,
                cut: [...main.querySelectorAll(".table-scroll")].filter((el) => el.scrollWidth > el.clientWidth).length,
            };
        }""")
        assert seen == {"sideways": False, "beside": True, "cut": 0}

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    def test_the_criteria_stand_under_the_description(self, page: Page, live_dashboard_url: str, width: int) -> None:
        self._open(page, live_dashboard_url, "", width)
        description = page.get_by_role("region", name="Description").bounding_box()
        criteria = page.get_by_role("region", name="Acceptance criteria").bounding_box()
        assert criteria["x"] == description["x"]
        assert criteria["y"] >= description["y"] + description["height"] - 1

    @pytest.mark.parametrize("width", [1440, 390])
    def test_a_long_command_scrolls_inside_itself(self, page: Page, live_dashboard_url: str, width: int) -> None:
        self._open(page, live_dashboard_url, "/checks", width)
        command = page.get_by_role("main").locator("code", has_text="tests/test_part_29.py")
        assert command.evaluate("""(el) => {
            el.scrollLeft = el.scrollWidth;
            return [el.scrollLeft > 0, el.getBoundingClientRect().height < 40];
        }""") == [True, True]
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


class TestATasksChanges:
    """A task's Changes as drawn (docs/design/look/14 and 08): the list of files, and a long diff beside or under it."""

    FILES = [f"frontend/src/pages/a-folder-with-a-rather-long-name/part{number}.jsx" for number in range(1, 9)]
    LINES = 5000

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    def _open(self, page: Page, url: str, width: int, lines: list[str] | None = None) -> None:
        sha = "b232eb1aa0c0ffee"
        files = [
            {"path": path, "status": "added", "added": self.LINES, "deleted": 0, "binary": False, "old_path": None}
            for path in self.FILES
        ]
        lines = lines or ["x" * 2000, *(f"line {number}" for number in range(2, self.LINES + 1))]
        text = "\n".join(f"+{line}" for line in lines)

        def as_changed(route) -> None:
            if route.request.url.split("?")[0].endswith("/changes"):
                route.fulfill(json={
                    "task_id": _TASK_BLOCKED_ID,
                    "base": {"branch": "main", "sha": "a" * 40},
                    "head": {"branch": "feat/x", "sha": sha},
                    "merged_as": None,
                    "files": files,
                    "totals": {"files": len(files), "added": self.LINES * len(files), "deleted": 0},
                    "empty_reason": None,
                })
                return
            route.fulfill(json={
                "path": "x", "old_path": None, "status": "added", "truncated": False,
                "diff": f"@@ -0,0 +1,{len(lines)} @@\n{text}\n",
            })

        page.route(re.compile(rf"/api/v1/tasks/{_TASK_BLOCKED_ID}/(changes|diff)"), as_changed)
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{url}/dashboard/tasks/{_TASK_BLOCKED_ID}/changes")
        expect(page.get_by_role("group", name="Diff")).to_be_visible()
        drawn(page)

    @pytest.mark.parametrize("width", [1440, 1100, 760, 390])
    def test_a_long_line_scrolls_inside_the_diff_only(self, page: Page, live_dashboard_url: str, width: int) -> None:
        self._open(page, live_dashboard_url, width)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        diff = page.get_by_role("group", name="Diff")
        # As wide as its longest line, to the last character.
        assert diff.evaluate("""(el) => {
            const cell = el.querySelectorAll(".diff__text")[1];
            const words = document.createRange();
            words.selectNodeContents(cell);
            el.scrollLeft = el.scrollWidth;
            return [el.scrollLeft > 0, words.getBoundingClientRect().right <= el.getBoundingClientRect().right];
        }""") == [True, True]
        assert page.evaluate("window.scrollX") == 0
        assert page.locator(".diff__line").count() == self.LINES + 1

    @pytest.mark.parametrize("width", [1440, 390])
    @pytest.mark.parametrize(
        "longest",
        ["船" * 300, "🚢" * 200, "👩‍👩‍👧‍👦" * 150, "\tテスト\tabc" * 40, "e\u0301" * 400, "é" * 400],
        ids=["chinese", "emoji", "joined-emoji", "tabs", "combining", "accented"],
    )
    def test_a_diff_is_as_wide_as_its_longest_line_is_drawn(
        self, page: Page, live_dashboard_url: str, longest: str, width: int
    ) -> None:
        # Whole blocks of 100 lines, which cut what goes past them, and the longest far from the first in sight.
        lines = [f"line {number}" for number in range(1, 301)]
        lines[249] = longest
        self._open(page, live_dashboard_url, width, lines)
        seen = page.get_by_role("group", name="Diff").evaluate("""(el) => {
            const cell = el.querySelectorAll(".diff__text")[250];
            cell.scrollIntoView({ block: "center" });
            el.scrollLeft = el.scrollWidth;
            const words = document.createRange();
            words.selectNodeContents(cell);
            const view = el.getBoundingClientRect();
            return { scrolled: el.scrollLeft > 0, after: view.right - words.getBoundingClientRect().right };
        }""")
        assert seen["scrolled"]
        # The page's gutter is after the last character, and no more than that and one wide character.
        assert 0 <= seen["after"] <= 24 + 16
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    def test_the_list_and_the_diff_are_two_blocks_under_the_tabs(
        self, page: Page, live_dashboard_url: str
    ) -> None:
        self._open(page, live_dashboard_url, 1440)
        seen = page.evaluate("""() => {
            const main = document.querySelector("main"), left = main.getBoundingClientRect().left;
            const words = (selector) => {
                const node = document.createTreeWalker(main.querySelector(selector), NodeFilter.SHOW_TEXT).nextNode();
                const range = document.createRange();
                range.selectNodeContents(node);
                return Math.round(range.getBoundingClientRect().left - left);
            };
            const box = (selector) => main.querySelector(selector).getBoundingClientRect();
            const files = box(".task-changes__files"), diff = box(".task-diff");
            return {
                edges: ["h1", ".tabs__link", ".task-changes__compared", ".file-pick"].map(words),
                under: [files, diff].map((part) => Math.round(part.top - box(".tabs").bottom)),
                beside: Math.round(diff.left - files.right),
            };
        }""")
        assert seen == {"edges": [20, 20, 39, 39], "under": [20, 20], "beside": 20}

    def test_on_a_phone_a_file_is_reached_and_left_by_touch(self, browser, live_dashboard_url: str) -> None:
        context = browser.new_context(has_touch=True, is_mobile=True, viewport={"width": 390, "height": 844})
        try:
            follow(context)
            page = context.new_page()
            self._open(page, live_dashboard_url, 390)
            file = page.get_by_role("button", name=self.FILES[4])
            heading = page.get_by_role("heading", name=self.FILES[4])
            assert file.bounding_box()["y"] < page.get_by_role("group", name="Diff").bounding_box()["y"]
            file.tap()
            expect(page.locator(".task-diff")).to_be_focused()
            expect(heading).to_be_in_viewport(ratio=1)
            page.get_by_role("button", name="Files", exact=True).tap()
            expect(file).to_be_focused()
            expect(file).to_be_in_viewport(ratio=1)
            page.unroute_all(behavior="ignoreErrors")
        finally:
            context.close()

    def test_a_file_and_the_diff_show_the_focus(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, 1440)
        page.get_by_role("button", name=self.FILES[1]).focus()
        for reached in (page.get_by_role("button", name=self.FILES[2]), page.get_by_role("group", name="Diff")):
            for _ in range(12):
                page.keyboard.press("Tab")
                if reached.evaluate("el => el === document.activeElement"):
                    break
            expect(reached).to_be_focused()
            drawn(page)
            assert reached.evaluate("""(el) => {
                const drawn = (node) => {
                    const style = getComputedStyle(node);
                    return (style.outlineStyle !== "none" && style.outlineWidth !== "0px") || style.boxShadow !== "none";
                };
                return drawn(el) || drawn(el.closest("tr") ?? el);
            }""")


class TestTheLook:
    """docs/design/look/README.md, measured on every route: blocks, bands, distances, contrast, and what a finger needs."""

    _PROJECT = f"/dashboard/projects/{_PROJECT_ID}"
    _LISTS = {
        "the backlog": ("backlog", ""), "an opened task": ("backlog", "?task=E2E-382"),
        "the findings": ("findings", ""), "an opened finding": ("findings", "?finding=E2E-F431"), "the notes": ("notes", ""),
    }
    _SPRINT = {"a sprint": "", "its board": "/board", "its activity": "/activity", "its checks": "/checks"}
    _TASK = {"a task": "", "its timeline": "/timeline", "its reviews": "/checks", "its runs": "/activity"}
    _PLAIN = {
        "projects": "/dashboard", "a project": _PROJECT, "the finished sprints": f"{_PROJECT}/finished-sprints",
        "a project's activity": f"{_PROJECT}/activity", "a waiting task": f"/dashboard/tasks/{_TASK_TODO_ID}",
        "the command line": "/dashboard/device", "nowhere": "/dashboard/nowhere",
    }
    ROUTES = [*_PLAIN, *_LISTS, *_SPRINT, *_TASK, "its changes", *TestSettingsWorkflowsAndMachines.PAGES]

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    def _open(self, page: Page, url: str, where: str, width: int) -> None:
        if where in self._LISTS:
            tab, query = self._LISTS[where]
            TestBacklogFindingsAndNotes()._open(page, url, tab, width, query=query)
        elif where in self._SPRINT:
            path = self._SPRINT[where]
            if path in ("", "/board"):
                TestSprintListAndBoard()._open(page, url, path, width)
            else:
                page.set_viewport_size({"width": width, "height": 900})
                page.goto(f"{url}/dashboard/sprints/{_SPRINT_ID}{path}")
        elif where in self._TASK:
            page.route(f"**/api/v1/tasks/{_TASK_BLOCKED_ID}/timeline", self._with_many_steps)
            TestATasksPages()._open(page, url, self._TASK[where], width)
        elif where == "its changes":
            TestATasksChanges()._open(page, url, width, lines=[f"line {number}" for number in range(1, 30)])
        elif where in self._PLAIN:
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(url + self._PLAIN[where])
        else:
            TestSettingsWorkflowsAndMachines._open(page, url, TestSettingsWorkflowsAndMachines.PAGES[where], width)
        expect(page.get_by_role("main").locator("h1, h2, table, p").first).to_be_attached()
        drawn(page)

    @staticmethod
    def _with_many_steps(route) -> None:
        """A task's timeline whose band has all it can have: the workflow, the steps folded away with a person's move among them, and a link."""
        move = {"kind": "move", "at": "2024-12-15T22:41:06Z", "from_step": "test", "to_step": "develop", "outcome": "failure", "made_by": "step",
                "actor": None, "reason": None, "subject": None, "run_id": None, "visit": None, "conditions": None, "rested_on": None,
                "led_to": None, "passed_over": []}
        by_a_person = {"made_by": "override", "outcome": "move", "actor": "ada", "reason": "Merge main into the branch first."}
        entries = [{**move, "id": f"tr-{number}", "seq": number, **(by_a_person if number == 3 else {})} for number in range(1, 25)]
        instance = {"id": "wfi-1", "owner_kind": "task", "owner_id": _TASK_BLOCKED_ID, "workflow_id": "development", "digest": "e7b224b90bd941a4",
                    "chosen_by": "project", "rule_position": None, "rule_text": None, "started_at": "2024-12-15T22:40:51Z", "ended_at": None}
        answer = route.fetch()
        route.fulfill(response=answer, json={**answer.json(), "instance": instance, "entries": entries})

    def test_every_route_is_measured(self) -> None:
        """A page that is added is measured too: every route of the table in routes.js has one here."""
        table = (Path(__file__).parents[1] / "frontend/src/app/routes.js").read_text(encoding="utf-8")
        named = set(re.findall(r'^    name: "([a-z-]+)"', table, re.MULTILINE))
        assert named == {
            "workspace", "workspace-settings", "definitions", "people", "machines", "machines-resources", "machine-resource",
            "worker", "set-password", "device", "project", "project-sprints", "project-backlog", "project-findings",
            "project-notes", "project-activity", "project-resources", "project-resource", "project-finished", "project-settings",
            "project-settings-workflow", "project-settings-roles", "project-settings-people", "project-settings-notes",
            "sprint", "sprint-board", "sprint-activity", "sprint-checks", "task", "task-timeline", "task-changes",
            "task-checks", "task-activity", "key",
        }, "add the new route to TestTheLook.ROUTES, then here"

    @pytest.mark.parametrize("where", ROUTES)
    def test_every_block_has_its_band_and_its_distance(self, page: Page, live_dashboard_url: str, where: str) -> None:
        """At every width, and on a phone every action is as high as a finger needs."""
        self._open(page, live_dashboard_url, where, 1440)
        broken = {}
        for width in (1440, 1920, 1024, 760, 390):
            page.set_viewport_size({"width": width, "height": 900})
            seen = look_support.measure(page)
            seen.pop("blocks")
            broken.update({f"{rule} at {width}": found for rule, found in seen.items() if found})
        assert broken == {}

    def test_a_title_cut_on_one_line_and_a_row_with_two_gaps_are_found(self, page: Page, live_dashboard_url: str) -> None:
        """The two rules hold the other pages only if they see a fault that is there."""
        self._open(page, live_dashboard_url, "a sprint", 1920)
        seen = look_support.measure(page)
        assert (seen["cut"], seen["apart"]) == ([], [])
        page.add_style_tag(content=".cell-line--title > a { display: block !important; max-width: 40px; white-space: nowrap !important; }")
        assert look_support.measure(page)["cut"]
        page.add_style_tag(content="main td:nth-child(4) { transform: translateX(400px); } main td:nth-child(n + 5) { transform: translateX(800px); }")
        assert look_support.measure(page)["apart"]

    @pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside the Manager"])
    def test_a_band_with_no_room_goes_on_on_another_line(self, page: Page, live_dashboard_url: str, beside: bool) -> None:
        """A workflow's name with a note and four things to do, in a page that is neither a phone's nor wide: no title gives letters up to them."""
        def changed_here(route) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json={**answer.json(), "workflows": [{**each, "origin": "changed"} for each in answer.json()["workflows"]]})

        page.route(f"**/api/v1/projects/{_PROJECT_ID}/definitions", changed_here)
        widths = (1200, 1280) if beside else (768, 800, 834, 900, 1024)
        self._open(page, live_dashboard_url, "workflow", widths[0])
        band = page.locator("#workflow-drawn").locator("..")
        expect(band).to_contain_text("changed for this project")
        if beside:
            page.get_by_role("button", name="Manager", exact=True).click()
            expect(page.locator(".manager-slot")).to_be_visible()
        for width in widths:
            page.set_viewport_size({"width": width, "height": 900})
            seen = look_support.measure(page)
            assert {rule: seen[rule] for rule in ("band", "gap", "sideways") if seen[rule]} == {}, width
            # Its title is in one line, and what stands beside it in one more.
            assert band.bounding_box()["height"] <= 80, width

    def test_needs_you_is_the_lightest_block_and_the_first(self, page: Page, live_dashboard_url: str) -> None:
        for where in ("projects", "a project", "a sprint", "a task"):
            self._open(page, live_dashboard_url, where, 1440)
            expect(page.locator(".section--needs")).to_have_count(1)
            assert page.evaluate("""() => {
                const needs = document.querySelector(".section--needs"), style = getComputedStyle(needs);
                return [style.backgroundColor, style.borderTopColor, getComputedStyle(needs.querySelector(".section-heading")).backgroundColor,
                    needs === document.querySelector("main .section")];
            }""") == ["rgb(30, 35, 41)", "rgb(69, 77, 89)", "rgb(39, 45, 53)", True], where

    #: What is on the frame, and what may be behind a text: half of the strongest line, or nearly nothing.
    _FRAME = ".bar, .strip"

    @pytest.mark.parametrize("width", [1920, 1440, 1024])
    def test_the_frame_s_text_is_read_over_the_strongest_line(self, page: Page, live_dashboard_url: str, width: int) -> None:
        for where in ("projects", "a project", "a sprint", "a task", "a project's activity"):
            self._open(page, live_dashboard_url, where, width)
            texts = look_support.on_the_frame(page, self._FRAME)
            assert len(texts) >= 7
            assert [each for each in texts if each["worst"] < 4.5] == [], where

    def test_on_a_phone_the_top_bar_is_plain_and_the_menu_has_the_pattern(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "a project", 390)
        images = "(el) => [el, ...el.querySelectorAll('*')].map((each) => getComputedStyle(each).backgroundImage).filter((image) => image.includes('arcs-')).length"
        assert page.locator(".strip").evaluate(images) == 0
        page.locator(".strip__menu").first.click()
        drawer = page.locator(".bar--drawer")
        expect(drawer).to_be_visible()
        drawn(page)
        assert drawer.evaluate(images) == 1
        texts = look_support.on_the_frame(page, ".bar--drawer")
        assert len(texts) >= 6 and [each for each in texts if each["worst"] < 4.5] == []

    @pytest.mark.parametrize("width", [1920, 1440, 1024])
    def test_the_arcs_are_one_band_and_stay_where_they_are(self, page: Page, live_dashboard_url: str, width: int) -> None:
        """From the window's right edge along the top bar, round the wordmark's corner and down to the left bar's foot."""
        self._open(page, live_dashboard_url, "an opened finding", width)
        page.get_by_role("main").evaluate("(main) => { main.style.minHeight = '3000px'; }")
        before = look_support.frame_picture(page)
        page.evaluate("scrollTo(0, 1500)")
        drawn(page)
        assert page.evaluate("scrollY") == 1500
        assert look_support.frame_picture(page) == before
        seams = look_support.seams(page)
        assert [each["name"] for each in seams if not each["whole"] or not each["lines"]] == [], seams
        assert len(seams) == 2 + (width - 232 - 1) // 232 + 4

    @pytest.mark.parametrize("width", [1440, 390])
    @pytest.mark.parametrize("where", ["", "set-password/s3cret"], ids=["sign in", "set a password"])
    def test_signing_in_has_the_pattern_over_the_window_and_none_behind_the_form(
        self, page: Page, live_dashboard_url: str, where: str, width: int
    ) -> None:
        page.route("**/api/v1/auth/password-links/*", lambda route: route.fulfill(
            json={"login": "ada", "name": "Ada Lovelace", "has_password": True}))
        page.route("**/api/v1/session", lambda route: route.fulfill(
            status=401, json={"error": "Sign in first.", "code": "unauthorized"}))
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_dashboard_url}/dashboard/{where}")
        expect(page.locator(".signed-out form")).to_be_visible()
        seen = look_support.measure(page)
        assert {rule: found for rule, found in seen.items() if found} == {}
        texts = look_support.on_the_frame(page, ".signed-out__brand, .centred__foot")
        assert texts and [each for each in texts if each["worst"] < 4.5] == []
        # Every corner of the window has lines, and behind the wordmark there is next to nothing of them.
        light = look_support.lightest(page, ".signed-out__brand .logo")
        assert min(light["corners"]) >= 100 and light["behind"] <= 45, light

    @pytest.mark.parametrize("width", [1440, 390])
    def test_what_opens_over_a_page_is_read_and_reached(self, page: Page, live_dashboard_url: str, width: int) -> None:
        def holds(name: str) -> None:
            seen = look_support.measure(page)
            assert {rule: seen[rule] for rule in ("contrast", "touch", "sideways") if seen[rule]} == {}, name

        self._open(page, live_dashboard_url, "a project", width)
        page.get_by_role("button", name="New sprint").first.click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        drawn(page)
        # A dialog has no blocks in it.
        assert dialog.evaluate("""(el) => [getComputedStyle(el).borderRadius, getComputedStyle(el).backgroundColor,
            el.querySelectorAll(".section").length]""") == ["12px", "rgb(27, 32, 38)", 0]
        holds("the dialog")
        page.keyboard.press("Escape")
        page.locator(".menu__trigger:visible").last.click()
        expect(page.get_by_role("menu")).to_be_visible()
        holds("a menu")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Manager", exact=True).click()
        expect(page.locator(".manager-slot")).to_be_visible()
        holds("the side bar")
        if width == 390:
            page.keyboard.press("Escape")
            page.locator(".strip__menu").first.click()
            expect(page.locator(".bar--drawer")).to_be_visible()
            holds("the menu of a phone")

    #: Every form and list with radio buttons or check boxes: where it is, what opens it, and how many choices it has at least.
    _CHOICES = {
        "a question's answers": ("a task", lambda page: None, 3),
        "a role's tools": ("roles", lambda page: (
            page.get_by_role("button", name=re.compile("^Edit")).first.click(), page.get_by_role("checkbox", name=re.compile("^Every tool")).uncheck()), 10),
        "how a task ends": ("a waiting task", lambda page: page.get_by_role("button", name="Close", exact=True).click(), 2),
        "what a task waits for": ("a sprint", lambda page: (
            page.get_by_role("button", name="New task", exact=True).click(), page.get_by_text("Make it wait for other tasks").click()), 2),
        "tasks for a sprint": ("the backlog", lambda page: (
            page.goto(page.url.replace(f"projects/{_PROJECT_ID}/backlog", f"sprints/{_SPRINT_ID}")),
            page.get_by_role("button", name="Add from backlog", exact=True).click()), 2),
        "a token's scopes": ("workspace", lambda page: page.get_by_role("button", name="New token", exact=True).first.click(), 1),
        "an administrator": ("people", lambda page: page.get_by_role("button", name="Add a person", exact=True).click(), 1),
        "a note for every project": ("a worker", lambda page: page.get_by_role("button", name="Write a note", exact=True).click(), 1),
    }

    @pytest.mark.parametrize("what", _CHOICES)
    def test_a_choice_is_touched_on_its_whole_row(self, page: Page, live_dashboard_url: str, what: str) -> None:
        """On a phone: at least 36px each, on its words as on its box, and none of it the next one's."""
        def asks(route) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json={**answer.json(), **_ASKED})

        where, opens, count = self._CHOICES[what]
        self._open(page, live_dashboard_url, where, 390)
        if where == "a task":
            page.route(f"**/api/v1/tasks/{_TASK_BLOCKED_ID}", asks)
            page.reload()
        opens(page)
        choices = page.locator("label").filter(has=page.locator("input[type=checkbox], input[type=radio]"))
        expect(choices.nth(count - 1)).to_be_visible()
        seen = look_support.measure(page)
        assert {rule: seen[rule] for rule in ("contrast", "touch", "sideways") if seen[rule]} == {}
        assert min(choices.evaluate_all("(all) => all.map((each) => each.getBoundingClientRect().height)")) >= 36

    #: Documents a merge changed, one after the other and before one that nothing changed, and frozen files a later step changed.
    _RESTS_ON = {
        "rests_on": [
            {"path": f"docs/adr/ADR-00{number}-a-decision-with-a-rather-long-name.md", "heading": "2. What is kept", "commit": "4b19f07" + "0" * 33,
             "changed": {"task_key": "E2E-7", "commit": "8d00b25" + "0" * 33, "default_commit": "9e00c26" + "0" * 33} if number < 53 else None}
            for number in (51, 52, 53, 54)
        ],
        "frozen": {"step": "plan", "commit": "4b19f07" + "0" * 33, "head": "8d00b25" + "0" * 33, "files": ["tests/a.py", "tests/b.py", "tests/c.py"],
                   "touched": [{"path": "tests/a.py", "step": "develop"}, {"path": "tests/b.py", "step": "develop"}]},
    }

    @staticmethod
    def _with_what_it_was_given(route) -> None:
        """A timeline of three visits, the last one given what the two before it said."""
        def visit(step: str, *records: dict) -> dict:
            run = {"id": f"run-{step}", "role_id": "developer", "backend": "claude_code", "model": "m", "cost_usd": 0.4, "started_at": "2024-12-15T22:41:06Z",
                   "start_read_from": "step_started", "given": [], "sent": [], "added": [], "kept": {"run": True, "prompt": True, "events": True}}
            parts = [{"name": name, "size": 2822, "place": "field", "digest": "fb32" * 16, "change": None, "records": found}
                     for name, found in (("task_title", []), ("feedback", list(records)), ("branch_name", []))]
            return {"kind": "visit", "step": step, "visit": 1, "shares_number": False, "run_id": run["id"], "runs": [run],
                    "started_at": run["started_at"], "start_read_from": "step_started", "ended_at": "2024-12-15T22:51:06Z", "open": False,
                    "started_from": None, "subject": None, "engine": [], "said": [], "moves": [], "move_out": None,
                    "given": {"run_id": run["id"], "read_from": "prompt", "compared_with_visit": None, "compared_with_run": None, "parts": parts, "removed": []}}

        handed_on = [{"kind": "run", "id": "run-test"}, {"kind": "run", "id": "run-develop"}, {"kind": "run", "id": "run-of-another-day"}]
        answer = route.fetch()
        route.fulfill(response=answer, json={**answer.json(), "entries": [visit("develop"), visit("test"), visit("review", *handed_on)]})

    @staticmethod
    def _given_opened(page: Page) -> None:
        for fold in page.get_by_role("button", name=re.compile("^What it was given")).all():
            fold.click()

    @staticmethod
    def _change_opened(page: Page) -> None:
        page.get_by_role("button", name="See what changed").first.click()
        expect(page.locator(".dialog .diff__line--add")).to_be_visible()

    @staticmethod
    def _folder_picked(page: Page) -> None:
        for folder in ("frontend", "src", "app"):
            page.locator(".folder-pick").filter(has_text=folder).click()

    #: What the pages of these tests do not have by themselves: where it is, how it is opened, and what a finger then has to reach.
    _STATES = {
        "documents that changed": ("a task", lambda page: None, [("See what changed", 2), ("Mark as read", 2), ("Accept", 3)]),
        "what changed in one": ("a task", _change_opened, []),
        "what a step was given": ("its timeline", _given_opened, [("From Develop", 1), ("From Test", 1), ("From the run run-of-another-day", 1)]),
        "a folder that was picked": ("its changes", _folder_picked, [("All files", 1), ("frontend", 1), ("src", 1)]),
        "a finding with others under it": ("an opened finding", lambda page: None, [("E2E-F9", 3)]),
    }

    @pytest.mark.parametrize("what", _STATES)
    def test_what_opens_in_a_page_is_touched_on_its_whole_height(self, page: Page, live_dashboard_url: str, what: str) -> None:
        """On a phone, in the states that a page has only with some records: at least 36px each, and nothing else over them."""
        def filled(**more: object):
            def answer_with(route) -> None:
                answer = route.fetch()
                route.fulfill(response=answer, json={**answer.json(), **more})
            return answer_with

        where, opens, reached = self._STATES[what]
        if where == "its changes":
            changes = TestATasksChanges()
            changes.FILES = [f"{folder}/part{number}.jsx" for folder in ("docs", "frontend/src/app", "frontend/src/ui", "tests") for number in range(9)]
            changes._open(page, live_dashboard_url, 390, lines=["one", "two"])
        else:
            self._open(page, live_dashboard_url, where, 390)
        if where == "a task":
            page.route(f"**/api/v1/tasks/{_TASK_BLOCKED_ID}", filled(**self._RESTS_ON))
            page.route(f"**/api/v1/tasks/{_TASK_BLOCKED_ID}/documents/diff?**", lambda route: route.fulfill(json={
                "diff": "@@ -8,3 +8,3 @@\n one\n-two\n+three\n four\n", "truncated": False, "cap_chars": 200000, "total_chars": 40}))
        elif where == "its timeline":
            page.route(f"**/api/v1/tasks/{_TASK_BLOCKED_ID}/timeline", self._with_what_it_was_given)
        elif where == "an opened finding":
            finding = next(each for each in _FINDINGS if each["finding_key"] == "E2E-F431")
            under = [{"id": f"finding-9{number}", "finding_key": f"E2E-F9{number}", "title": "The same"} for number in range(3)]
            page.route(f"**/api/v1/projects/{_PROJECT_ID}/findings/E2E-F431", lambda route: route.fulfill(json={**finding, "duplicates": under}))
        if where != "its changes":
            page.reload()
        expect(page.locator("main h2").filter(visible=True).first).to_be_visible()
        drawn(page)
        opens(page)
        for name, count in reached:
            expect(page.locator("a, button").filter(has_text=re.compile(f"^{name}")).filter(visible=True)).to_have_count(count)
        seen = look_support.measure(page)
        assert {rule: seen[rule] for rule in ("band", "contrast", "touch", "sideways") if seen[rule]} == {}

    @pytest.mark.parametrize("width", [1440, 390])
    def test_what_a_press_came_to_is_as_far_from_the_frame_as_a_block(self, page: Page, live_dashboard_url: str, width: int) -> None:
        self._open(page, live_dashboard_url, "a sprint", width)
        page.route(f"**/api/v1/sprints/{_SPRINT_ID}/pause", lambda route: route.fulfill(status=409, json={"error": "It is paused already.", "code": "conflict"}))
        page.get_by_role("button", name="Pause", exact=True).click()
        expect(page.locator(".page-notice")).to_contain_text("It is paused already.")
        assert look_support.measure(page)["gap"] == []

    def test_the_pattern_is_served_by_foreman(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "projects", 1440)
        files = page.evaluate("performance.getEntriesByType('resource').map((entry) => entry.name).filter((name) => name.endsWith('.svg'))")
        assert sorted(re.sub(r".*/(arcs-[a-z]+(?:-in)?).*", r"\1", name) for name in files) == ["arcs-bar", "arcs-header"]
        for name in files:
            answer = page.request.get(name)
            assert name.startswith(live_dashboard_url) and answer.status == 200
            assert answer.headers["content-type"].startswith("image/svg+xml")


class TestOneThingOneBox:
    """docs/design/look/README.md, "One thing, one box", on every route: how a page is divided (one_box_support.py says the rules)."""

    ROUTES = one_box_support.routes()

    #: What a page of a route holds only by the rest of its address: something opened, another list, one narrowed until nothing is left.
    ALSO = {
        "an opened task": "/projects/:projectId/backlog?task=harbour-later-9",
        "an opened finding": "/projects/:projectId/findings?finding=HAR-F1",
        "every finding": "/projects/:projectId/findings?state=all",
        "a project's workers": "/machines?project=:projectId",
        "a project's resources": "/machines/resources?project=:projectId",
        "a project's waits": "/machines/resources?project=:projectId&tab=waits",
        "a resource of a project": "/machines/resources/:resourceName?project=:projectId",
        "a worker's resource": "/machines/resources/gpu?worker=:workerName",
        "a picked step": "/tasks/:taskId/activity?run=run-28",
        "a task's path": "/projects/:projectId/settings/workflow?task=:taskId",
        "a task in the backlog": "/tasks/harbour-later-1",
        "a finished sprint": "/sprints/harbour-past-1",
        "nowhere": "/no/such/page",
        "a task that is gone": "/tasks/gone",
    }

    #: What a page shows somebody else, or once something broke: its address, and what the server says instead, by the API's path.
    INSTEAD = {
        "nobody signed in": ("/", "session", None),
        "no projects yet": ("/", "workspace", {"projects": []}),
        "the people, to a member": ("/people", "session", {"is_administrator": False}),
        "the workers, to a member": ("/machines", "session", {"is_administrator": False}),
        "a worker, to a member": ("/machines/workers/:workerName", "session", {"is_administrator": False}),
        "roles that cannot be used": ("/projects/:projectId/settings/roles", "projects/harbour/definitions", {"broken": [
            {"kind": "role", "id": "pilot", "name": "Pilot", "origin": "changed", "reason": "It names no model.", "text": "x"}]}),
        "workflows that cannot be used": ("/roles-and-workflows", "definitions", {"broken": [
            {"kind": "workflow", "id": "ferry", "name": "Ferry", "origin": "changed", "reason": "It has no step.", "text": "x"}]}),
    }

    #: The blocks of the pages that had a list, or what was opened from it, in several.
    BLOCKS = {
        "/projects/:projectId/backlog": ["Tasks of the backlog"],
        "/projects/:projectId/backlog?task=harbour-later-9": ["Tasks of the backlog", "HAR-32"],
        "/projects/:projectId/findings": ["Findings"],
        "/projects/:projectId/findings?finding=HAR-F1": ["Findings", "HAR-F1"],
        "/projects/:projectId/activity": ["Activity"],
        "/projects/:projectId/finished-sprints": ["Finished sprints"],
        "/projects/:projectId/settings/workflow": ["Standard Development", "Which workflow is used"],
        "/projects/:projectId/settings/roles": ["Roles"],
        "/projects/:projectId/settings/people": ["People"],
        "/projects/:projectId/settings/notes": ["Notes", "Given to steps"],
        "/sprints/:sprintId": ["Needs you", "Tasks", "Sprint"],
        "/sprints/:sprintId/activity": ["Activity", "Sprint"],
        "/tasks/:taskId/timeline": ["Steps"],
        "/tasks/:taskId/activity?run=run-28": ["Steps", "Review"],
        "/machines": ["Workers"],
        "/machines/resources?project=:projectId": ["Resources"],
        "/people": ["People"],
        "/:key": ["What has the key HAR-900"],
    }

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    @staticmethod
    def _open(page: Page, served: tuple[str, dict[str, str]], pattern: str) -> None:
        url, given = served
        failed: list[str] = []
        page.on("response", lambda response: failed.append(response.url) if response.status >= 500 else None)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(url + one_box_support.address(pattern, given))
        expect(page.locator("h1").first).to_be_visible()
        drawn(page)
        assert failed == [], "the page could not read what it shows"

    @staticmethod
    def _said(page: Page, found: list[str]) -> None:
        """Fails with the page and with every fault, each of which names its block: whole, in a log that cuts a comparison short."""
        if found:
            pytest.fail("\n  ".join([page.url, *found]), pytrace=False)

    def _is_divided(self, page: Page) -> None:
        """At a desktop's width and at a phone's."""
        found = []
        for width in (390, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            found += [f"at {width}px, {fault}" for fault in one_box_support.faults(page)]
        self._said(page, found)

    @pytest.mark.parametrize("route", ROUTES)
    def test_with_something_to_show(self, page: Page, filled, route: str) -> None:
        self._open(page, filled, self.ROUTES[route])
        # An address of something that is not there would show nothing of the route's own page.
        expect(page.locator("h1").first).not_to_have_text(re.compile("^There is no|^Nothing is at|could not be shown"))
        self._is_divided(page)
        self._said(page, list(one_box_support.reach_of_the_filters(page)))

    @pytest.mark.parametrize("route", ROUTES)
    def test_with_nothing_to_show(self, page: Page, bare, route: str) -> None:
        self._open(page, bare, self.ROUTES[route])
        self._is_divided(page)

    @pytest.mark.parametrize("where", ALSO)
    def test_what_an_address_opens(self, page: Page, filled, where: str) -> None:
        self._open(page, filled, self.ALSO[where])
        self._is_divided(page)
        self._said(page, list(one_box_support.reach_of_the_filters(page)))

    @pytest.mark.parametrize("state", INSTEAD)
    def test_what_somebody_else_sees_and_what_broke(self, page: Page, filled, state: str) -> None:
        pattern, asked, instead = self.INSTEAD[state]

        def answer(route) -> None:
            if instead is None:
                route.fulfill(status=401, json={"error": "Sign in first.", "code": "unauthorized"})
            else:
                had = route.fetch()
                route.fulfill(response=had, json={**had.json(), **instead})

        page.route(f"{filled[0]}/api/v1/{asked}", answer)
        self._open(page, filled, pattern)
        self._is_divided(page)

    @pytest.mark.parametrize("pattern", BLOCKS)
    def test_what_belongs_together_is_one_block(self, page: Page, filled, pattern: str) -> None:
        self._open(page, filled, pattern)
        names = [re.match(r'"([^"]*)"', name)[1] for name in one_box_support.divided(page)["blocks"]]
        assert names == self.BLOCKS[pattern], page.url

    @pytest.mark.parametrize("fault", one_box_support.ON_PURPOSE)
    def test_a_fault_made_on_purpose_is_found(self, page: Page, filled, fault: str) -> None:
        pattern, _, said = one_box_support.ON_PURPOSE[fault]
        self._open(page, filled, pattern)
        assert one_box_support.faults(page) == [], page.url
        one_box_support.break_on_purpose(page, fault)
        found = []
        # What looks right is found by use.
        for each in chain(one_box_support.faults(page), one_box_support.reach_of_the_filters(page)):
            found.append(each)
            if each.startswith(said):
                break
        else:
            pytest.fail("\n  ".join([f"not found: {said}", *found]), pytrace=False)
        print("\n".join(found))

    def test_a_list_in_two_blocks_is_given_away_by_its_filter(self, page: Page, filled) -> None:
        self._open(page, filled, "/projects/:projectId/activity")
        page.evaluate("""() => {
            const other = document.querySelector("main .section").cloneNode(false);
            other.innerHTML = "<div class=section-heading><h2 class=section-heading__title>Yesterday</h2></div><p>12 sailings</p>";
            document.querySelector("main .section").after(other);
            document.querySelector("main [role=search] input").addEventListener("input", () => other.querySelector("p").replaceChildren("None"));
        }""")
        found = next(one_box_support.reach_of_the_filters(page), "nothing")
        assert found.startswith('a filter apart from its list: "Filter activity" is in "Activity" (which has no title), and what it filters in "Yesterday"')

    @pytest.mark.parametrize("boats", [
        '{ name: "boats", pattern: "/boats", level: "workspace", title: "Boats" },',
        "{name:'boats',pattern:'/boats'},",
        '{\n    name: "boats",\n    pattern: "/boats",\n    only: ({ key }) => ![undefined, "x"].includes({ key }.key),\n  },',
        '// Where the boats are.\n  { name: "boats",\n    pattern: "/boats" },',
    ], ids=["one line", "one line, close", "several lines", "two lines"])
    def test_a_route_is_read_however_its_lines_are_broken(self, boats: str) -> None:
        table = 'const x = 1;\nexport const ROUTES = [\n  { name: "ferries", pattern: "/ferries/:ferryId" },\n  %s\n];\nconst y = 2;\n'
        assert one_box_support.routes(table % boats) == {"ferries": "/ferries/:ferryId", "boats": "/boats"}

    @pytest.mark.parametrize("boats", [
        '{ pattern: "/boats", name: "boats" },', '{ name: "boats", pattern: BOATS },', '{ name: "boats", pattern: "/boats" + "/all" },',
        '{ name: "boats", level: "workspace", pattern: "/boats" },', '{ name: "boats", pattern: `/${BOATS}` },', '...BOATS,', '{ ...BOATS },', 'route("boats", "/boats"),', 'BOATS,',
    ])
    def test_a_route_that_is_not_read_is_refused_with_its_text(self, boats: str) -> None:
        with pytest.raises(AssertionError, match="routes.js is written in a way this does not read: .*(boats|BOATS)"):
            one_box_support.routes('export const ROUTES = [\n  { name: "ferries", pattern: "/ferries" },\n  %s\n];\n' % boats)

    def test_a_table_of_routes_that_is_somewhere_else_or_has_one_name_twice_is_refused(self) -> None:
        with pytest.raises(AssertionError, match="has no table"):
            one_box_support.routes('export const ROUTES = [{ name: "ferries", pattern: "/ferries" }].concat(BOATS);\n')
        with pytest.raises(AssertionError, match="one name"):
            one_box_support.routes('export const ROUTES = [\n  { name: "a", pattern: "/a" },\n  { name: "a", pattern: "/b" },\n];\n')

    def test_an_address_that_needs_something_unknown_is_not_passed_over(self) -> None:
        with pytest.raises(AssertionError, match="/ferries/:ferryId needs ferryId"):
            one_box_support.address("/ferries/:ferryId", one_box_support.FILLED)


class TestAPickedStep:
    """What a picked step of a task's Activity says of itself, beside or under what happened."""

    SUBJECT = "feat: a task's Overview, decision and Timeline in the new look, commits in mono and empty radio buttons (E2E-3)"

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    @pytest.mark.parametrize("width", [390, 800])
    def test_the_commits_a_merge_brought_in_are_read_whole(
        self, page: Page, live_dashboard_url: str, width: int
    ) -> None:
        run = {
            "id": "run-9", "step": "merge", "role_id": "_builtin:merge", "model": None, "backend": "builtin",
            "status": "completed", "outcome": "success", "started_at": "2024-12-24T10:00:00Z",
            "finished_at": "2024-12-24T10:00:02Z", "duration_ms": 2000, "cost_usd": 0, "tokens": 0,
        }
        output = {
            "run_id": "run-9", "task_id": _TASK_BLOCKED_ID, "prompt": None, "prompt_truncated": False,
            "transcript": [{"at": "2024-12-24T10:00:02Z", "kind": "engine.merge", "text": "",
                            "data": {"branch": "feat/x", "target": "main", "sha": "c6aa057aaaa"}}],
            "transcript_truncated": False, "total_entries": 1, "cap_chars": 200000, "raw_entries": 0,
            "raw_included": False, "session": None,
            "merge": {
                "target_before": "0db4ca5bbbb", "commits_total": 2,
                "commits": [{"sha": "c248621ae45e", "subject": self.SUBJECT * 2}, {"sha": "0a5b562ffff", "subject": "x" * 200}],
                "changes": {"files": [], "files_total": 9, "added": 383, "removed": 4},
            },
        }
        page.route(re.compile(rf"/api/v1/tasks/{_TASK_BLOCKED_ID}/runs(\?|$)"), lambda route: route.fulfill(
            json={"runs": [run], "total": 1, "limit": 25, "offset": 0}))
        page.route(re.compile(r"/runs/run-9/output"), lambda route: route.fulfill(json=output))
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/tasks/{_TASK_BLOCKED_ID}/activity")
        subject = page.get_by_role("complementary", name="About this step").get_by_text(self.SUBJECT)
        expect(subject).to_be_visible()
        drawn(page)
        assert page.locator(".run-changes__subject").evaluate_all(
            "(all) => all.map((el) => [el.scrollWidth <= el.clientWidth, el.getBoundingClientRect().right <= innerWidth - 16])"
        ) == [[True, True], [True, True]]
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


class TestTheSideBarAndTheSmallPages:
    """The side bar beside a page (docs/design/look/17), signing in (18) and the pages that hold one thing."""

    # Where the details column stands: beside the main one, or under it and as wide.
    _COLUMNS = """() => {
        const box = (selector) => document.querySelector(selector).getBoundingClientRect();
        const main = box(".with-details__main"), aside = box(".with-details__aside");
        return {
            beside: aside.left >= main.right - 1 && aside.top < main.bottom,
            under: aside.top >= main.bottom - 1 && Math.abs(aside.width - main.width) <= 1,
            sideways: document.documentElement.scrollWidth > window.innerWidth,
        };
    }"""

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    @staticmethod
    def _slid_in(page: Page):
        slot = page.locator(".manager-slot")
        expect(slot).to_be_visible()
        drawn(page)
        return slot

    @pytest.mark.parametrize("width", [1920, 1440])
    @pytest.mark.parametrize(
        ("path", "bar"),
        [(f"tasks/{_TASK_BLOCKED_ID}", "Agent"), (f"sprints/{_SPRINT_ID}", "Manager"), (f"projects/{_PROJECT_ID}", "Manager")],
        ids=["task", "sprint", "project"],
    )
    def test_the_details_column_gives_way_to_the_side_bar_and_comes_back(
        self, page: Page, live_dashboard_url: str, path: str, bar: str, width: int
    ) -> None:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_dashboard_url}/dashboard/{path}")
        expect(page.locator(".with-details__aside")).to_be_visible()
        expect(page.locator(".with-details__main > *").first).to_be_visible()
        drawn(page)
        assert page.evaluate(self._COLUMNS) == {"beside": True, "under": False, "sideways": False}
        toggle = page.get_by_role("button", name=bar, exact=True)
        toggle.click()
        assert self._slid_in(page).bounding_box()["width"] == 380
        assert page.evaluate(self._COLUMNS) == {"beside": False, "under": True, "sideways": False}
        page.get_by_role("complementary", name=bar).get_by_role("button", name=re.compile("^Close")).click()
        expect(page.locator(".manager-slot")).to_have_count(0)
        drawn(page)
        assert page.evaluate(self._COLUMNS) == {"beside": True, "under": False, "sideways": False}

    @pytest.mark.parametrize("width", [1920, 1440])
    def test_an_opened_finding_has_the_page_beside_the_side_bar_and_the_list_comes_back(
        self, page: Page, live_dashboard_url: str, width: int
    ) -> None:
        TestBacklogFindingsAndNotes()._open(page, live_dashboard_url, "findings", width, query="?finding=E2E-F408")
        rows, opened = page.locator(".with-details__main"), page.locator(".with-opened__aside")
        expect(rows).to_be_visible()
        page.get_by_role("button", name="Manager", exact=True).click()
        self._slid_in(page)
        expect(rows).to_be_hidden()
        expect(opened).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.get_by_role("button", name="Manager", exact=True).click()
        expect(rows).to_be_visible()
        expect(opened).to_be_visible()
        page.get_by_role("button", name="Manager", exact=True).click()
        self._slid_in(page)
        opened.get_by_role("button", name="Findings", exact=True).click()
        expect(rows).to_be_visible()
        expect(opened).to_have_count(0)

    @pytest.mark.parametrize("width", [1024, 390])
    def test_over_the_page_the_side_bar_holds_the_focus_and_gives_it_back(
        self, page: Page, live_dashboard_url: str, width: int
    ) -> None:
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/sprints/{_SPRINT_ID}")
        toggle = page.get_by_role("button", name="Manager", exact=True)
        toggle.click()
        self._slid_in(page)
        expect(page.get_by_role("textbox", name="Message to the manager")).to_be_focused()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.keyboard.press("Escape")
        expect(page.locator(".manager-slot")).to_have_count(0)
        expect(toggle).to_be_focused()

    @pytest.mark.parametrize("width", [1920, 1440, 1024, 390])
    @pytest.mark.parametrize("where", ["sign in", "set-password/s3cret", "device?code=ABCD-EFGH", "nowhere", "tasks/gone"])
    def test_a_page_that_holds_one_thing_is_whole_and_in_the_middle(
        self, page: Page, live_dashboard_url: str, where: str, width: int
    ) -> None:
        api = "**/api/v1"
        page.route(f"{api}/auth/password-links/*", lambda route: route.fulfill(
            json={"login": "ada", "name": "Ada Lovelace", "has_password": True}))
        page.route(f"{api}/auth/device/codes/*", lambda route: route.fulfill(json={
            "user_code": "ABCD-EFGH", "client_name": "foreman on laptop",
            "created_at": "2026-12-28T06:00:00Z", "expires_at": "2026-12-28T06:10:00Z"}))
        if where == "sign in":
            page.route(f"{api}/session", lambda route: route.fulfill(
                status=401, json={"error": "Sign in first.", "code": "unauthorized"}))
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/{'' if where == 'sign in' else where}")
        heading = {
            "sign in": "Sign in", "set-password/s3cret": "Set your password", "device?code=ABCD-EFGH": "Sign in the command line",
            "nowhere": "Nothing is at this address", "tasks/gone": "This task could not be shown",
        }[where]
        expect(page.get_by_role("heading", level=1, name=heading)).to_be_visible()
        drawn(page)
        seen = page.evaluate("""() => {
            const card = document.querySelector(".centred-card"), box = card.getBoundingClientRect();
            const room = card.parentElement.closest("main, body").getBoundingClientRect();
            return {
                sideways: document.documentElement.scrollWidth > window.innerWidth,
                cut: [...card.querySelectorAll(":not(.visually-hidden)")].filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 1).length,
                middle: Math.abs((box.left + box.right) / 2 - (room.left + room.right) / 2) <= 8,
            };
        }""")
        assert seen == {"sideways": False, "cut": 0, "middle": True}
