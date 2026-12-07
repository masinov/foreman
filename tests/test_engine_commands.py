"""The engine command table: its schema, the store round-trip, the lock view.

These tests cover the durable control channel on its own — schema shape,
persistence, and the token-free engine lock view. How a resident engine *acts*
on a command lives in ``tests/test_serve.py``; how the CLI queues one lives in
``tests/test_cli.py``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from foreman.store import INTEGRITY_ERRORS

from foreman.store.postgres_migrations import POSTGRES_BASELINE_VERSION, POSTGRES_MIGRATIONS
from foreman.domain.models import (
    ENGINE_COMMAND_STATUSES,
    ENGINE_COMMANDS,
    ENGINE_COMMANDS_NEEDING_A_RESIDENT_ENGINE,
    EngineLockView,
    Project,
    Sprint,
    Task,
)
from foreman.store import ForemanStore


class EngineCommandSchemaTests(unittest.TestCase):
    """The shape of `engine_commands` in a migrated database."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = ForemanStore(Path(self._temp.name) / "foreman.db")
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.conn = self.store._connection

    def test_engine_commands_has_the_documented_columns(self) -> None:
        columns = {
            row["column_name"]: row["is_nullable"]
            for row in self.conn.execute(
                "SELECT column_name, is_nullable FROM information_schema.columns"
                " WHERE table_schema = current_schema() AND table_name = 'engine_commands'"
            ).fetchall()
        }

        self.assertEqual(
            set(columns),
            {
                "id",
                "project_id",
                "command",
                "task_id",
                "requested_by",
                "requested_at",
                "status",
                "acknowledged_at",
                "completed_at",
                "result_detail",
                "backend",
            },
        )
        for required in ("project_id", "command", "requested_by", "requested_at", "status"):
            self.assertEqual(columns[required], "NO", required)
        self.assertEqual(columns["task_id"], "YES", "task_id must be nullable")

    def test_the_lookup_index_covers_project_status_and_request_time(self) -> None:
        row = self.conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = current_schema()"
            " AND tablename = 'engine_commands'"
            " AND indexname = 'idx_engine_commands_project_status'"
        ).fetchone()

        self.assertIsNotNone(row)
        self.assertIn("(project_id, status, requested_at)", row["indexdef"])

    def test_foreign_keys_cascade_from_projects_and_tasks(self) -> None:
        rules = {
            row["referenced"]: (row["on_delete"], row["definition"])
            for row in self.conn.execute(
                "SELECT confrelid::regclass::text AS referenced, confdeltype::text AS on_delete,"
                " pg_get_constraintdef(oid) AS definition FROM pg_constraint"
                " WHERE conrelid = 'engine_commands'::regclass AND contype = 'f'"
            ).fetchall()
        }
        # 'c' is ON DELETE CASCADE.
        self.assertEqual(rules["projects"][0], "c")
        self.assertIn("FOREIGN KEY (project_id)", rules["projects"][1])
        self.assertEqual(rules["tasks"][0], "c")
        self.assertIn("FOREIGN KEY (task_id)", rules["tasks"][1])

    def test_the_command_and_status_vocabularies_are_constrained(self) -> None:
        self.store.save_project(
            Project(id="p", name="P", repo_path="/tmp/p", workflow_id="development")
        )
        now = datetime.now(timezone.utc).isoformat()

        for command, status in (("self_destruct", "pending"), ("pause", "in_flight")):
            with self.assertRaises(INTEGRITY_ERRORS):
                with self.conn:
                    self.conn.execute(
                        "INSERT INTO engine_commands (id, project_id, command, requested_by,"
                        " requested_at, status) VALUES ('c1', 'p', %s, 'me', %s, %s)",
                        (command, now, status),
                    )

    def test_the_python_vocabulary_matches_the_schema_constraint(self) -> None:
        """The CHECK constraint and the model tuples must not drift apart."""

        sql = dict((v, s) for v, _d, s in POSTGRES_MIGRATIONS)[POSTGRES_BASELINE_VERSION]
        start = sql.index("CREATE TABLE engine_commands")
        table = sql[start:sql.index(");", start)]
        # The command names are those of the last migration that set them.
        commands = table
        for _version, _description, later in sorted(POSTGRES_MIGRATIONS):
            if "ADD CONSTRAINT engine_commands_command_check" in later:
                commands = later
        for name in ENGINE_COMMANDS:
            self.assertIn(f"'{name}'", commands)
        for status in ENGINE_COMMAND_STATUSES:
            self.assertIn(f"'{status}'", table)
        for name in ENGINE_COMMANDS_NEEDING_A_RESIDENT_ENGINE:
            self.assertIn(name, ENGINE_COMMANDS)


class EngineCommandStoreTests(unittest.TestCase):
    """`ForemanStore` must round-trip commands and advance their lifecycle."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = ForemanStore(Path(self._temp.name) / "foreman.db")
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.store.save_project(
            Project(
                id="project-1",
                name="Demo",
                repo_path=self._temp.name,
                workflow_id="development",
            )
        )
        self.store.save_sprint(
            Sprint(id="sprint-1", project_id="project-1", title="S", status="active")
        )
        self.store.save_task(
            Task(
                id="task-1",
                sprint_id="sprint-1",
                project_id="project-1",
                title="Task one",
                status="todo",
            )
        )

    def test_enqueue_round_trips_every_field(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id="project-1",
            command="stop_task",
            requested_by="alice",
            task_id="task-1",
        )

        stored = self.store.get_engine_command(command.id)
        assert stored is not None
        self.assertEqual(stored.project_id, "project-1")
        self.assertEqual(stored.command, "stop_task")
        self.assertEqual(stored.requested_by, "alice")
        self.assertEqual(stored.task_id, "task-1")
        self.assertEqual(stored.status, "pending")
        self.assertTrue(stored.requested_at)
        self.assertIsNone(stored.acknowledged_at)
        self.assertIsNone(stored.completed_at)
        self.assertIsNone(stored.result_detail)

    def test_a_command_without_a_task_is_allowed(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id="project-1", command="pause", requested_by="bob"
        )
        stored = self.store.get_engine_command(command.id)
        assert stored is not None
        self.assertIsNone(stored.task_id)

    def test_an_unknown_command_name_is_refused_before_it_reaches_the_database(self) -> None:
        with self.assertRaises(ValueError) as caught:
            self.store.enqueue_engine_command(
                project_id="project-1", command="explode", requested_by="bob"
            )
        self.assertIn("explode", str(caught.exception))

    def test_next_pending_returns_the_oldest_and_skips_settled_commands(self) -> None:
        first = self.store.enqueue_engine_command(
            project_id="project-1", command="pause", requested_by="a"
        )
        second = self.store.enqueue_engine_command(
            project_id="project-1", command="resume", requested_by="b"
        )

        self.assertEqual(self.store.next_pending_engine_command("project-1").id, first.id)
        self.store.mark_engine_command(first.id, "completed", detail="done")
        self.assertEqual(self.store.next_pending_engine_command("project-1").id, second.id)
        self.store.mark_engine_command(second.id, "rejected", detail="nope")
        self.assertIsNone(self.store.next_pending_engine_command("project-1"))

    def test_next_pending_is_scoped_to_one_project(self) -> None:
        self.store.save_project(
            Project(
                id="project-2",
                name="Other",
                repo_path=self._temp.name,
                workflow_id="development",
            )
        )
        self.store.enqueue_engine_command(
            project_id="project-2", command="pause", requested_by="a"
        )

        self.assertIsNone(self.store.next_pending_engine_command("project-1"))

    def test_marking_acknowledged_then_completed_stamps_both_times(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id="project-1", command="pause", requested_by="a"
        )

        acknowledged = self.store.mark_engine_command(command.id, "acknowledged")
        assert acknowledged is not None
        self.assertEqual(acknowledged.status, "acknowledged")
        self.assertTrue(acknowledged.acknowledged_at)
        self.assertIsNone(acknowledged.completed_at)

        completed = self.store.mark_engine_command(
            command.id, "completed", detail="Engine paused."
        )
        assert completed is not None
        self.assertEqual(completed.status, "completed")
        self.assertEqual(completed.result_detail, "Engine paused.")
        self.assertTrue(completed.completed_at)
        self.assertEqual(
            completed.acknowledged_at,
            acknowledged.acknowledged_at,
            "completing must not clear the acknowledgement stamp",
        )

    def test_marking_an_unknown_status_is_refused(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id="project-1", command="pause", requested_by="a"
        )
        with self.assertRaises(ValueError):
            self.store.mark_engine_command(command.id, "half_done")

    def test_marking_a_missing_command_returns_none(self) -> None:
        self.assertIsNone(self.store.mark_engine_command("cmd-nope", "completed"))

    def test_list_is_newest_first_and_filterable_by_status(self) -> None:
        old = self.store.enqueue_engine_command(
            project_id="project-1", command="pause", requested_by="a"
        )
        new = self.store.enqueue_engine_command(
            project_id="project-1", command="resume", requested_by="b"
        )
        self.store.mark_engine_command(old.id, "rejected", detail="stale")

        listed = self.store.list_engine_commands("project-1")
        self.assertEqual([c.id for c in listed], [new.id, old.id])

        self.assertEqual(
            [c.id for c in self.store.list_engine_commands("project-1", status="pending")],
            [new.id],
        )
        self.assertEqual(
            [c.id for c in self.store.list_engine_commands("project-1", status="rejected")],
            [old.id],
        )

    def test_list_honours_the_limit(self) -> None:
        for _ in range(5):
            self.store.enqueue_engine_command(
                project_id="project-1", command="pause", requested_by="a"
            )
        self.assertEqual(len(self.store.list_engine_commands("project-1", limit=2)), 2)

    def test_deleting_a_task_cascades_to_its_commands(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id="project-1",
            command="stop_task",
            requested_by="a",
            task_id="task-1",
        )

        self.store.delete_task("task-1")

        self.assertIsNone(self.store.get_engine_command(command.id))


class EngineLockViewTests(unittest.TestCase):
    """`get_engine_lock` must expose who holds a project without the token."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = ForemanStore(Path(self._temp.name) / "foreman.db")
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.store.save_project(
            Project(
                id="project-1",
                name="Demo",
                repo_path=self._temp.name,
                workflow_id="development",
            )
        )

    def test_no_engine_means_no_view(self) -> None:
        self.assertIsNone(self.store.get_engine_lock("project-1"))

    def test_the_view_reports_the_holder_and_the_lease_window(self) -> None:
        lease = self.store.acquire_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-a",
            lease_token="secret-token",
            duration_seconds=120,
        )
        assert lease is not None

        view = self.store.get_engine_lock("project-1")
        assert view is not None
        self.assertIsInstance(view, EngineLockView)
        self.assertEqual(view.project_id, "project-1")
        self.assertEqual(view.holder_id, "holder-a")
        self.assertEqual(view.acquired_at, lease.acquired_at)
        self.assertEqual(view.heartbeat_at, lease.heartbeat_at)
        self.assertEqual(view.expires_at, lease.expires_at)

    def test_the_view_carries_no_lease_token(self) -> None:
        self.store.acquire_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-a",
            lease_token="secret-token",
        )

        view = self.store.get_engine_lock("project-1")
        assert view is not None
        self.assertNotIn("secret-token", repr(view))
        self.assertFalse(hasattr(view, "lease_token"))

    def test_a_task_lease_is_not_an_engine_lock(self) -> None:
        self.store.acquire_lease(
            project_id="project-1",
            resource_type="task",
            resource_id="task-1",
            holder_id="holder-a",
            lease_token="token",
        )
        self.assertIsNone(self.store.get_engine_lock("project-1"))

    def test_a_released_lock_is_no_longer_reported(self) -> None:
        self.store.acquire_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-a",
            lease_token="token",
        )
        self.store.release_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-a",
            lease_token="token",
        )
        self.assertIsNone(self.store.get_engine_lock("project-1"))

    def test_heartbeat_age_and_expiry_are_computed_from_the_stamps(self) -> None:
        now = datetime(2026, 9, 4, 12, 0, 0, tzinfo=timezone.utc)
        view = EngineLockView(
            project_id="project-1",
            holder_id="holder-a",
            acquired_at="2026-09-04T11:55:00Z",
            heartbeat_at="2026-09-04T11:59:30Z",
            expires_at="2026-09-04T12:01:30Z",
        )

        self.assertAlmostEqual(view.heartbeat_age_seconds(now), 30.0)
        self.assertFalse(view.is_expired(now))
        self.assertTrue(view.is_expired(now + timedelta(minutes=5)))

    def test_an_unparseable_stamp_degrades_instead_of_raising(self) -> None:
        view = EngineLockView(
            project_id="project-1",
            holder_id="holder-a",
            acquired_at="whenever",
            heartbeat_at="whenever",
            expires_at="whenever",
        )
        self.assertIsNone(view.heartbeat_age_seconds())
        self.assertFalse(view.is_expired())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
