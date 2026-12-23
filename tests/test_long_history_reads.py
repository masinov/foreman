"""FOR-356: a page of a project with a long history never loads that history.

The reads are judged by the rows they take from the database, not by time:
every row the store reads is a ``postgres.Row``, and the project's old events
(of another task, in a finished sprint) carry a mark no such page shows.
"""

from __future__ import annotations

import asyncio
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.selection import PULLED_EVENT, pulled_task_ids
from foreman.store import ForemanStore, postgres
from sign_in_support import signed_in_dashboard_app

MARK = "old-history"
OLD_EVENTS = 40


class LongHistoryCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        self.address = self.new_database()
        self.store = ForemanStore(self.address)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.store.save_project(
            Project(id="p", name="P", repo_path=str(self.repo), workflow_id="development",
                    settings={"task_selection_mode": "autonomous"})
        )
        self.sprint = self.store.save_sprint(Sprint(id="now", project_id="p", title="Now", status="active"))
        self.store.save_sprint(Sprint(id="before", project_id="p", title="Before", status="completed"))
        backlog = self.store.ensure_backlog("p", created_at="2026-11-01T00:00:00Z")
        for task_id, sprint_id in (("a", "now"), ("b", "now"), ("filed", backlog.id), ("old", "before")):
            self.store.save_task(
                Task(id=task_id, sprint_id=sprint_id, project_id="p", title=task_id,
                     status="done" if sprint_id == "before" else "todo")
            )
        for task_id in ("a", "b", "old"):
            self.store.save_run(
                Run(id=f"run-{task_id}", task_id=task_id, project_id="p", role_id="developer",
                    workflow_step="develop", agent_backend="claude_code", status="completed", outcome="done",
                    created_at="2026-11-02T00:00:00Z", completed_at="2026-11-02T00:01:00Z")
            )

    def event(self, event_id: str, at: str, *, task: str | None, sprint: str | None = None,
              event_type: str = PULLED_EVENT, **payload: object) -> None:
        self.store.save_event(
            Event(id=event_id, run_id=f"run-{task}" if task else None, task_id=task, project_id="p",
                  sprint_id=None if task else "now", event_type=event_type, timestamp=at,
                  payload={**({"sprint_id": sprint} if sprint else {}), **payload})
        )


class PulledTaskIdsTests(LongHistoryCase):
    def test_the_tasks_taken_into_this_sprint_oldest_first_each_once(self) -> None:
        # Saved out of the order of their times: the time orders them.
        self.event("e3", "2026-11-03T03:00:00Z", task="a", sprint="now")
        self.event("e1", "2026-11-03T01:00:00Z", task="b", sprint="now")
        self.event("e4", "2026-11-03T04:00:00Z", task="b", sprint="now")
        self.event("other-sprint", "2026-11-03T00:00:00Z", task="old", sprint="before")
        self.event("no-task", "2026-11-03T00:00:00Z", task=None, sprint="now")
        self.event("no-sprint", "2026-11-03T00:00:00Z", task="old")
        self.event("other-type", "2026-11-03T00:00:00Z", task="old", sprint="now",
                   event_type="human.task_planned")

        self.assertEqual(pulled_task_ids(self.store, self.sprint), ["b", "a"])

    def test_another_projects_events_do_not_count(self) -> None:
        self.event("e1", "2026-11-03T01:00:00Z", task="a", sprint="now")

        self.assertEqual(self.store.event_task_ids("p", PULLED_EVENT, sprint_id="now"), ["a"])
        self.assertEqual(self.store.event_task_ids("q", PULLED_EVENT, sprint_id="now"), [])


class PagesOfALongHistoryTests(LongHistoryCase):
    def setUp(self) -> None:
        super().setUp()
        for n in range(OLD_EVENTS):
            self.event(f"{MARK}-{n}", f"2026-11-02T00:00:{n:02d}Z", task="old",
                       event_type="agent.message", text=MARK)
        self.event("pulled", "2026-11-03T01:00:00Z", task="a", sprint="now")
        self.app = signed_in_dashboard_app(self.address)

    def old_events_loaded(self, path: str) -> tuple[dict, int]:
        """The answer of one read, and how many of the old events it took from the database."""

        rows: list[postgres.Row] = []
        make = postgres.Row.__new__

        def recorded(cls, values, index):
            row = make(cls, values, index)
            rows.append(row)
            return row

        async def call() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.get(f"/api/v1{path}")

        with mock.patch.object(postgres.Row, "__new__", recorded):
            response = asyncio.run(call())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(rows, "the read took no row: this test no longer sees what is read")
        return response.json(), sum(any(MARK in str(value) for value in tuple(row)) for row in rows)

    def test_the_count_sees_a_read_of_the_whole_history(self) -> None:
        body, loaded = self.old_events_loaded("/tasks/old/history")
        self.assertEqual(loaded % OLD_EVENTS, 0)
        self.assertGreaterEqual(loaded, OLD_EVENTS)
        self.assertGreaterEqual(len(body["events"]), OLD_EVENTS)

    def test_a_sprint_a_backlog_the_board_and_a_tasks_page_load_none_of_it(self) -> None:
        reads = {
            "sprint": ["/sprints/now", "/sprints/now/tasks", "/sprints/now/workflow", "/sprints/now/activity"],
            "backlog": ["/projects/p/backlog"],
            "board": ["/projects/p/board"],
            "task": ["/tasks/a", "/tasks/a/timeline", "/tasks/a/workflow", "/tasks/a/changes",
                     "/tasks/a/checks", "/tasks/a/runs"],
            "left bar": ["/workspace", "/projects/p/sprints?status=active&status=planned&order=queue",
                         "/projects/p/sprints?status=completed&limit=1&order=recent"],
        }
        for page, paths in reads.items():
            for path in paths:
                with self.subTest(page=page, path=path):
                    self.assertEqual(self.old_events_loaded(path)[1], 0)

    def test_what_foreman_started_is_still_counted(self) -> None:
        self.assertEqual(self.old_events_loaded("/sprints/now")[0]["started_by_foreman"], 1)
        self.assertEqual(self.old_events_loaded("/projects/p/backlog")[0]["foreman"]["started"], 1)
        self.assertEqual(self.old_events_loaded("/projects/p/board")[0]["sprint"]["started_by_foreman"], 1)


if __name__ == "__main__":
    unittest.main()
