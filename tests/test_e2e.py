"""Browser-driven end-to-end tests for the Foreman dashboard.

These tests require Playwright and Chromium browser binaries.  Install with:

    ./venv/bin/pip install playwright pytest-playwright
    ./venv/bin/playwright install chromium

The pytest-playwright plugin is off by default (``addopts`` in
``pyproject.toml``), so these tests are skipped in an ordinary run, as they
are when the playwright package is missing. Run them with the plugin on:

    ./venv/bin/python -m pytest -o addopts="" tests/test_e2e.py

Add ``--browser-channel chrome`` to use an installed Google Chrome in place of
Playwright's Chromium. A Postgres server is needed (``FOREMAN_TEST_POSTGRES_URL``,
``docs/TESTING.md``), and so is the built frontend. CI runs them in a job of
their own with ``FOREMAN_REQUIRE_BROWSER_TESTS=1``, where a test that would be
skipped fails (``tests/conftest.py``).

The fixture starts a real uvicorn server with a seeded Postgres database and
serves the built React frontend assets from
``foreman/dashboard_frontend_dist/``.  No Vite dev server or network access is
required: a request to another host is refused, and fails the test that made it.
"""

from __future__ import annotations

import re
import socket
import threading
import time
import unittest
from urllib.parse import urlsplit

try:
    import pytest
except ImportError as exc:  # pragma: no cover - exercised in minimal envs.
    raise unittest.SkipTest("pytest package not installed") from exc

from foreman.domain.models import Project, Sprint, Task
from foreman.domain.resources import MakingTask, Resource
from foreman.store import ForemanStore
from sign_in_support import signed_in_dashboard_app

# ---------------------------------------------------------------------------
# Skip the entire module if Playwright or Chromium is unavailable.
# ---------------------------------------------------------------------------

try:
    import playwright  # noqa: F401
    from playwright.sync_api import Page, expect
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


@pytest.fixture(autouse=True)
def nothing_from_another_host(context):
    """The browser with the network to other hosts refused: a page that asks for one fails its test."""

    asked: list[str] = []

    def refuse(route) -> None:
        asked.append(route.request.url)
        route.abort()

    context.route(_is_elsewhere, refuse)
    yield
    assert asked == [], "a page asked another host"


@pytest.fixture(scope="session")
def live_dashboard_url(postgres_server):
    """Start a real uvicorn dashboard server with seeded test data."""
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
    _seed_database(db_path)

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

    yield base_url

    server.should_exit = True
    thread.join(timeout=5)
    postgres_server.drop(db_name)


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

class TestWorkspace:

    def test_project_list_visible(self, dashboard_page: Page) -> None:
        expect(dashboard_page.get_by_role("link", name="E2E Test Project", exact=True)).to_be_visible()

    def test_text_is_in_the_faces_foreman_serves(self, dashboard_page: Page) -> None:
        """The wordmark is Fraunces 600 at 18 px and the page Hanken Grotesk, from this server's own files."""
        expect(dashboard_page.locator(".logo").first).to_be_visible()
        seen = dashboard_page.evaluate("""async () => {
            await document.fonts.ready;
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


class TestProjectNavigation:

    def test_open_project_shows_sprint_queue(self, dashboard_page: Page) -> None:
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

    def test_create_sprint_appears_in_the_queue(self, dashboard_page: Page) -> None:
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

    @pytest.mark.parametrize("width", [390, 660, 760, 1100, 1440])
    @pytest.mark.parametrize("place", ["", f"/projects/{_PROJECT_ID}"], ids=["workspace", "project"])
    def test_a_long_sprint_title_is_cut_and_the_buttons_stay(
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
        rows = page.locator(".needs-you tbody tr")
        expect(rows).to_have_count(3)
        drawn = page.locator(".needs-you .table-scroll").evaluate("""(box) => ({
            over: box.scrollWidth - box.clientWidth,
            right: box.getBoundingClientRect().right,
            buttons: [...box.querySelectorAll(".needs-you__action .button")].map((each) => each.getBoundingClientRect().right),
            facts: [...box.querySelectorAll("td.needs-you__facts")].map((each) => each.getBoundingClientRect().width),
            what: box.querySelector("td.needs-you__what").getBoundingClientRect().width,
        })""")
        assert drawn["over"] <= 0
        assert len(drawn["buttons"]) == 3
        assert max(drawn["buttons"]) <= drawn["right"]
        title = rows.first.locator(".needs-you__facts").get_by_text(self._SPRINT)
        expect(title).to_have_attribute("title", self._SPRINT)
        if width == 1440:
            assert drawn["what"] > max(drawn["facts"])


class TestADecision:

    @pytest.mark.parametrize("width", [390, 1440])
    @pytest.mark.parametrize(
        ("task_id", "changes"),
        [
            (_TASK_BLOCKED_ID, {}),
            (_TASK_TODO_ID, {"in_backlog": True, "status": "todo"}),
            (
                _TASK_BLOCKED_ID,
                {
                    "blocked_kind": "question",
                    "question": {
                        "question": "Which store holds it?",
                        "options": ["Postgres", "A file"],
                        "recommendation": {"option": 1, "why": "It is there."},
                        "role_id": "developer",
                        "step": "develop",
                        "asked_at": "2026-11-02T14:02:00Z",
                    },
                },
            ),
        ],
        ids=["decision", "backlog", "question"],
    )
    def test_stands_between_two_lines_from_edge_to_edge(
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
        drawn = decision.evaluate("""(el) => {
            const main = el.closest("main").getBoundingClientRect(), box = el.getBoundingClientRect();
            const line = (node, side) => {
                const style = getComputedStyle(node);
                return [style[`border${side}Width`], style[`border${side}Style`], style[`border${side}Color`]].join(" ");
            };
            const next = el.nextElementSibling;
            return {
                lines: [line(el, "Top"), line(el, "Bottom")],
                frame: line(next.querySelector(".tabs__nav"), "Bottom"),
                // Nothing over it, or under it, draws a second one, and the tabs come right after it.
                doubled: [
                    getComputedStyle(el.previousElementSibling).borderBottomWidth,
                    ...[next, ...next.children].map((node) => getComputedStyle(node).borderTopWidth),
                ].filter((size) => size !== "0px"),
                gap: next.getBoundingClientRect().top - box.bottom,
                tabs: next.classList.contains("tabs"),
                edges: [box.left - main.left, main.right - box.right],
            };
        }""")
        assert drawn["frame"].startswith("1px solid")
        assert drawn["lines"] == [drawn["frame"], drawn["frame"]]
        assert drawn["doubled"] == []
        assert drawn["tabs"] and abs(drawn["gap"]) < 0.5
        assert drawn["edges"] == [0, 0]


class TestResourcesOnAPhone:

    @pytest.mark.parametrize("page_of", ["", f"/{_LONG_NAME}"], ids=["list", "page"])
    def test_not_confirmed_beside_a_long_name_is_read_whole(
        self, page: Page, live_dashboard_url: str, page_of: str
    ) -> None:
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_dashboard_url}/dashboard/projects/{_PROJECT_ID}/resources{page_of}")
        mark = page.get_by_role("main").get_by_text("Not confirmed", exact=True)
        expect(mark).to_be_visible()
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

    WAIT = "Staging environment in use by FOR-258, since "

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
        expect(page.get_by_role("main").get_by_text(self.WAIT)).to_be_visible()

    @pytest.mark.parametrize("width", [1440, 390])
    @pytest.mark.parametrize("path", ["", "/board"], ids=["list", "board"])
    def test_no_page_scrolls_sideways_and_a_wait_is_read_whole(
        self, page: Page, live_dashboard_url: str, path: str, width: int
    ) -> None:
        self._open(page, live_dashboard_url, path, width)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page.get_by_role("main").get_by_text(self.WAIT).evaluate("el => el.scrollWidth <= el.parentElement.clientWidth")

    @pytest.mark.parametrize("width", [1440, 1360, 1024, 390])
    def test_approve_is_never_cut_off(self, page: Page, live_dashboard_url: str, width: int) -> None:
        self._open(page, live_dashboard_url, "", width)
        assert page.get_by_role("button", name=re.compile("^Approve")).evaluate("""(el) => {
            const box = el.getBoundingClientRect(), list = el.closest(".table-scroll").getBoundingClientRect();
            return box.right <= list.right && box.right <= window.innerWidth;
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
            return [main.querySelector("h1"), main.querySelector(".tabs__link"), main.querySelector("th"), main.querySelector("tbody td")].map(left);
        }""")
        assert edges == [24, 24, 24, 24]

    def test_on_a_phone_a_row_is_two_lines_with_approve_beside_its_title(
        self, page: Page, live_dashboard_url: str
    ) -> None:
        self._open(page, live_dashboard_url, "", 390)
        row = page.get_by_role("row").filter(has=page.get_by_role("button", name=re.compile("^Approve")))
        title, button, status = (
            row.get_by_role("link").bounding_box(),
            row.get_by_role("button").bounding_box(),
            row.get_by_text("Waiting for merge approval").bounding_box(),
        )
        assert button["y"] < title["y"] + title["height"] and button["x"] >= title["x"] + title["width"]
        assert status["y"] >= title["y"] + title["height"]
        assert status["x"] + status["width"] <= 390 - 16 + 1

    def test_the_board_is_drawn_and_remembers_what_a_person_folds(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, "/board", 1440)
        # A heading is 13.5px (FOR-F419), 500, and the lines fall from the tabs' to the end of the page.
        heading = page.get_by_role("region", name="Queued").get_by_role("heading")
        assert heading.evaluate("el => [getComputedStyle(el).fontSize, getComputedStyle(el).fontWeight]") == ["13.5px", "500"]
        assert page.evaluate("""() => {
            const at = (selector) => document.querySelector(selector).getBoundingClientRect();
            return [at(".board").top - at(".tabs").bottom, at(".page-stack").bottom - at(".board").bottom].map(Math.round);
        }""") == [0, 0]
        develop = page.get_by_role("button", name="Show Develop")
        assert develop.evaluate("el => el.parentElement.getBoundingClientRect().width") == 40
        # By the keyboard, with the ring to be seen, and as it was left on the next visit.
        page.get_by_role("button", name="Fold Queued").focus()
        page.keyboard.press("Enter")
        folded = page.get_by_role("button", name="Show Queued")
        expect(folded).to_be_visible()
        page.reload()
        expect(folded).to_be_visible()
        page.keyboard.press("Tab")
        folded.focus()
        assert folded.evaluate("el => getComputedStyle(el).boxShadow") != "none"
        page.keyboard.press("Enter")
        expect(page.get_by_role("button", name="Fold Queued")).to_be_visible()


class TestATasksChanges:
    """A task's Changes as drawn (docs/design/look/14 and 08): the list of files, and a long diff beside or under it."""

    FILES = [f"frontend/src/pages/a-folder-with-a-rather-long-name/part{number}.jsx" for number in range(1, 9)]
    LINES = 5000

    @pytest.fixture(autouse=True)
    def _let_go(self, page: Page):
        yield
        page.unroute_all(behavior="ignoreErrors")

    def _open(self, page: Page, url: str, width: int) -> None:
        sha = "b232eb1aa0c0ffee"
        files = [
            {"path": path, "status": "added", "added": self.LINES, "deleted": 0, "binary": False, "old_path": None}
            for path in self.FILES
        ]
        text = "\n".join(["+" + "x" * 2000, *(f"+line {number}" for number in range(2, self.LINES + 1))])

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
                "diff": f"@@ -0,0 +1,{self.LINES} @@\n{text}\n",
            })

        page.route(re.compile(rf"/api/v1/tasks/{_TASK_BLOCKED_ID}/(changes|diff)"), as_changed)
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{url}/dashboard/tasks/{_TASK_BLOCKED_ID}/changes")
        expect(page.get_by_role("group", name="Diff")).to_be_visible()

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

    def test_the_list_hangs_from_the_tabs_line_and_keeps_the_left_edge(
        self, page: Page, live_dashboard_url: str
    ) -> None:
        self._open(page, live_dashboard_url, 1440)
        drawn = page.evaluate("""() => {
            const main = document.querySelector("main"), left = main.getBoundingClientRect().left;
            const words = (selector) => {
                const node = document.createTreeWalker(main.querySelector(selector), NodeFilter.SHOW_TEXT).nextNode();
                const range = document.createRange();
                range.selectNodeContents(node);
                return Math.round(range.getBoundingClientRect().left - left);
            };
            const box = (selector) => main.querySelector(selector).getBoundingClientRect();
            const files = box(".task-changes__files"), diff = box(".task-changes__diff");
            return {
                edges: ["h1", ".tabs__link", ".task-changes__compared", ".file-pick"].map(words),
                under: [files, diff].map((part) => Math.round(part.top - box(".tabs").bottom)),
                beside: Math.round(diff.left - files.right),
            };
        }""")
        assert drawn == {"edges": [24, 24, 24, 24], "under": [0, 0], "beside": 0}

    @pytest.mark.browser_context_args(has_touch=True, is_mobile=True)
    def test_on_a_phone_a_file_is_reached_and_left_by_touch(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, 390)
        file = page.get_by_role("button", name=self.FILES[4])
        heading = page.get_by_role("heading", name=self.FILES[4])
        assert file.bounding_box()["y"] < page.get_by_role("group", name="Diff").bounding_box()["y"]
        file.tap()
        expect(heading).to_be_focused()
        expect(heading).to_be_in_viewport(ratio=1)
        page.get_by_role("button", name="Files", exact=True).tap()
        expect(file).to_be_focused()
        expect(file).to_be_in_viewport(ratio=1)

    def test_a_file_and_the_diff_show_the_focus(self, page: Page, live_dashboard_url: str) -> None:
        self._open(page, live_dashboard_url, 1440)
        page.get_by_role("button", name=self.FILES[1]).focus()
        for reached in (page.get_by_role("button", name=self.FILES[2]), page.get_by_role("group", name="Diff")):
            for _ in range(12):
                page.keyboard.press("Tab")
                if reached.evaluate("el => el === document.activeElement"):
                    break
            expect(reached).to_be_focused()
            assert reached.evaluate("""(el) => {
                const drawn = (node) => {
                    const style = getComputedStyle(node);
                    return (style.outlineStyle !== "none" && style.outlineWidth !== "0px") || style.boxShadow !== "none";
                };
                return drawn(el) || drawn(el.closest("tr") ?? el);
            }""")
