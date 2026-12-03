"""A task's review findings are collected at its first merge only (ADR-0045 section 2).

A task with any merge before the one being collected is not collected: a
merge recorded before collecting existed counts as one.
"""

from __future__ import annotations

import pytest
from sqlite_reasons import OLD_SCHEMA
import tempfile
import unittest
from pathlib import Path

from foreman.domain.models import Event, Project, Sprint, Task
from foreman.store import ForemanStore, _SCHEMA_MIGRATIONS_DDL
from foreman.store.migrations import MIGRATIONS

from review_collecting_support import StoreCase


class OnlyTheFirstMergeWaits(StoreCase):
    def merge_again(self, task: Task, n: int) -> None:
        self.store.save_event(Event(
            id=f"again{n}", run_id=f"mr{task.id[1:]}", task_id=task.id, project_id="p1",
            event_type="engine.merge", timestamp=f"2026-12-{n:02d}T00:00:00Z", payload={"sha": f"m{n}"}))

    def test_a_second_merge_leaves_the_first_ones_row(self) -> None:
        task = self.merged()
        self.collector.collect_waiting(self.project)
        before = self.store.review_collection("p1", task.task_key)
        self.merge_again(task, 1)
        self.assertEqual(self.store.review_collection("p1", task.task_key), before)
        self.assertEqual([m.event_id for m in self.store.task_merges("p1", task.task_key)], ["me1", "again1"])

    def test_a_task_merged_before_collecting_existed_is_not_collected_at_its_next_merge(self) -> None:
        task = self.merged()
        # What an upgrade leaves: the merge in task_merges, and no row for it.
        self.store._connection.execute("DELETE FROM review_collections")
        self.store._connection.commit()
        self.merge_again(task, 1)
        self.assertIsNone(self.store.review_collection("p1", task.task_key))
        self.assertEqual(self.store.waiting_review_collections("p1"), [])

    def test_a_merge_by_an_update_of_an_event_is_the_same(self) -> None:
        task = self.merged()
        self.store._connection.execute("DELETE FROM review_collections")
        self.store.save_event(Event(
            id="plain", run_id="mr1", task_id=task.id, project_id="p1", event_type="engine.note",
            timestamp="2026-12-02T00:00:00Z", payload={}))
        self.store._connection.execute("UPDATE events SET event_type = 'engine.merge' WHERE id = 'plain'")
        self.store._connection.commit()
        self.assertIsNone(self.store.review_collection("p1", task.task_key))

    def test_another_task_still_waits(self) -> None:
        self.merged(1)
        other = self.merged(2)
        self.assertTrue(self.store.review_collection("p1", other.task_key).waiting)


class AMergeBeforeTheUpgrade(unittest.TestCase):
    @pytest.mark.sqlite_only(OLD_SCHEMA)
    def test_a_database_at_schema_42_with_an_earlier_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ForemanStore(Path(tmp) / "foreman.db")
            store._connection.executescript(_SCHEMA_MIGRATIONS_DDL)
            store.migrate([m for m in MIGRATIONS if m[0] <= 41])
            store.save_project(Project(id="p1", name="P", repo_path=tmp, workflow_id="development"))
            store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
            store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", task_key="FOR-1"))
            store._connection.execute(
                "INSERT INTO runs (id, task_id, project_id, role_id, workflow_step, agent_backend, created_at) "
                "VALUES ('r1', 't1', 'p1', '_builtin:merge', 'merge', 'builtin', '2026-01-01')")
            # Written as a database of that schema had it: events had no numbers yet.
            store._connection.execute(
                "INSERT INTO events (id, run_id, task_id, project_id, event_type, timestamp, payload_json) "
                "VALUES ('e1', 'r1', 't1', 'p1', 'engine.merge', '2026-01-01T00:00:00Z', '{}')")
            store._connection.commit()
            store.migrate([m for m in MIGRATIONS if m[0] <= 42])
            self.assertIsNone(store.review_collection("p1", "FOR-1"), "merges before 42 are not collected")
            store.close()
            store = ForemanStore(Path(tmp) / "foreman.db")
            self.addCleanup(store.close)
            self.assertEqual(store.upgrade(), [v for v, _, _ in MIGRATIONS if v >= 43])
            store.save_event(Event(id="e2", run_id="r1", task_id="t1", project_id="p1",
                                   event_type="engine.merge", timestamp="2026-02-01T00:00:00Z", payload={}))
            self.assertIsNone(store.review_collection("p1", "FOR-1"))
            self.assertEqual(len(store.task_merges("p1", "FOR-1")), 2)


if __name__ == "__main__":
    unittest.main()
