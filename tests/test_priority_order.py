"""Priority sorts one way: a higher number goes first, in a sprint and in the backlog (FOR-252).

Until 2026-12-07 a sprint's tasks ran lower priority number first while the
backlog's autonomous pull took higher first (ADR-0028). The owner decided on
one direction, higher first everywhere. Migration 59 negated the priority of
the unfinished tasks of every sprint, so no sprint changed its order.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from foreman.domain.models import Project, Sprint
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.selection import backlog_ready_for_foreman
from foreman.store import ForemanStore
from foreman.store.base import _LEDGER_DDL
from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS

from engine_support import RepoTestCase

NOW = "2026-12-07T09:00:00+00:00"

# Filed in this order, with these priorities: the order given is not the
# priority's, so a list in filing order fails the tests.
ROWS = (("low", -2), ("middle", 0), ("high", 5), ("also-middle", 0))
BY_PRIORITY = ["high", "middle", "also-middle", "low"]


def _project(store: ForemanStore, repo_path: str, mode: str) -> Project:
    project = Project(
        id="proj",
        name="Order",
        repo_path=repo_path,
        workflow_id="development",
        settings={"task_selection_mode": mode},
    )
    store.save_project(project)
    return project


def _file(store: ForemanStore, sprint_id: str, *, status: str = "todo", rows=ROWS) -> None:
    # Written as a task was at schema 58: later migrations add columns ``save_task`` writes.
    for index, (task_id, priority) in enumerate(rows):
        with store._connection:
            store._connection.execute(
                "INSERT INTO tasks (id, sprint_id, project_id, title, status, priority, "
                "order_index, created_at) VALUES (%s, %s, 'proj', %s, %s, %s, %s, %s)",
                (f"{sprint_id}-{task_id}", sprint_id, task_id, status, priority, index, NOW),
            )


def _names(tasks, sprint_id: str) -> list[str]:
    return [t.id.removeprefix(f"{sprint_id}-") for t in tasks]


class HigherFirstTests(RepoTestCase):
    def setUp(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.repo_path = str(repo_path)
        self.store = ForemanStore(str(db_path))
        self.store.initialize()
        self.addCleanup(self.store.close)

    def _orchestrator(self) -> ForemanOrchestrator:
        return ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows)

    def test_in_a_sprint_the_higher_number_goes_first(self) -> None:
        project = _project(self.store, self.repo_path, "directed")
        self.store.save_sprint(Sprint(id="s", project_id="proj", title="Sprint", status="active"))
        _file(self.store, "s")

        # The board's order and every task list.
        self.assertEqual(_names(self.store.list_tasks(sprint_id="s"), "s"), BY_PRIORITY)
        # The engine's choice.
        task = self._orchestrator().select_next_task(project)
        assert task is not None
        self.assertEqual(task.id, "s-high")

    def test_in_the_backlog_the_higher_number_goes_first(self) -> None:
        project = _project(self.store, self.repo_path, "autonomous")
        backlog = self.store.ensure_backlog("proj", created_at=NOW)
        _file(self.store, backlog.id)

        self.assertEqual(_names(backlog_ready_for_foreman(self.store, project), backlog.id), BY_PRIORITY)
        tasks, _, _ = self.store.page_backlog_tasks("proj", statuses=["todo"])
        self.assertEqual(_names(tasks, backlog.id), BY_PRIORITY)

        # With nothing planned, the autonomous pull takes the highest.
        self.store.save_sprint(Sprint(id="s", project_id="proj", title="Sprint", status="active"))
        task = self._orchestrator().select_next_task(project)
        assert task is not None
        self.assertEqual(task.id, f"{backlog.id}-high")


def _old_sprint(store: ForemanStore) -> None:
    """An active sprint as it was written at schema 58 (``save_sprint`` writes columns that came later)."""

    with store._connection:
        store._connection.execute(
            "INSERT INTO sprints (id, project_id, title, status, order_index, created_at, started_at, kind) "
            "VALUES ('s', 'proj', 'Sprint', 'active', 0, %s, %s, 'sprint')",
            (NOW, NOW),
        )


class TheMigrationKeepsEverySprintsOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ForemanStore(Path(temp.name) / "foreman.db")
        self.addCleanup(self.store.close)
        self.store._connection.executescript(_LEDGER_DDL)
        self.store.migrate([m for m in POSTGRES_MIGRATIONS if m[0] < 59])
        self.assertEqual(self.store.schema_version(), 58)
        # Written as a project was at schema 58: ``save_project`` writes the
        # project's merge resource too, whose table came later (schema 60).
        with self.store._connection:
            self.store._connection.execute(
                "INSERT INTO projects (id, name, repo_path, methodology, workflow_id, "
                "default_branch, autonomy_level, settings_json, created_at, updated_at) "
                "VALUES ('proj', 'Order', %s, 'development', 'development', 'main', "
                "'supervised', %s, %s, %s)",
                (temp.name, '{"task_selection_mode": "directed"}', NOW, NOW),
            )

    def _priorities(self, sprint_id: str) -> dict[str, int]:
        return {t.id.removeprefix(f"{sprint_id}-"): t.priority for t in self.store.list_tasks(sprint_id=sprint_id)}

    def test_an_unfinished_sprint_keeps_its_order(self) -> None:
        _old_sprint(self.store)
        # Before: lower number first. "low" (-2) ran first, then the two 0s, then "high" (5).
        _file(self.store, "s")
        before = ["low", "middle", "also-middle", "high"]
        # A task under way and a blocked one are unfinished too.
        _file(self.store, "s", status="blocked", rows=(("blocked", 3),))
        _file(self.store, "s", status="in_progress", rows=(("started", -1),))

        self.assertEqual(self.store.migrate([m for m in POSTGRES_MIGRATIONS if m[0] <= 59]), [59])

        unfinished = [n for n in _names(self.store.list_tasks(sprint_id="s"), "s") if n in before]
        self.assertEqual(unfinished, before)
        self.assertEqual(
            self._priorities("s"),
            {"low": 2, "middle": 0, "high": -5, "also-middle": 0, "blocked": -3, "started": 1},
        )

    def test_finished_tasks_and_the_backlog_are_left_as_they_were(self) -> None:
        _old_sprint(self.store)
        _file(self.store, "s", status="done", rows=(("done", 4),))
        _file(self.store, "s", status="cancelled", rows=(("cancelled", -4),))
        backlog = self.store.ensure_backlog("proj", created_at=NOW)
        _file(self.store, backlog.id)

        self.store.migrate()

        self.assertEqual(self._priorities("s"), {"done": 4, "cancelled": -4})
        self.assertEqual(self._priorities(backlog.id), dict(ROWS))
