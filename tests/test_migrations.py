"""Tests for the Foreman schema migration framework."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from foreman.domain.models import (
    AUTONOMY_LEVELS,
    RUN_STATUSES,
    SPRINT_STATUSES,
    TASK_STATUSES,
    TASK_TYPES,
    Project,
    Run,
    Sprint,
    Task,
)
from foreman.store import INTEGRITY_ERRORS, ForemanStore
from foreman.store.base import _LEDGER_DDL
from foreman.store.postgres_migrations import POSTGRES_BASELINE_VERSION, POSTGRES_MIGRATIONS

VERSIONS = sorted(m[0] for m in POSTGRES_MIGRATIONS)


def _make_store(db_path: str | Path = ":memory:") -> ForemanStore:
    store = ForemanStore(db_path)
    store.upgrade()
    return store


class MigrationListIntegrityTests(unittest.TestCase):
    """Verify the POSTGRES_MIGRATIONS list is internally consistent."""

    def test_migrations_list_is_non_empty(self) -> None:
        self.assertGreater(len(POSTGRES_MIGRATIONS), 0)

    def test_versions_are_consecutive_from_the_baseline(self) -> None:
        self.assertEqual(
            VERSIONS,
            list(range(POSTGRES_BASELINE_VERSION, POSTGRES_BASELINE_VERSION + len(POSTGRES_MIGRATIONS))),
        )

    def test_all_entries_have_non_empty_description_and_sql(self) -> None:
        for version, description, sql in POSTGRES_MIGRATIONS:
            self.assertTrue(description.strip(), f"migration {version} has empty description")
            self.assertTrue(sql.strip(), f"migration {version} has empty sql")


class FreshInstallTests(unittest.TestCase):
    """A brand-new database must reach the latest schema version after initialize()."""

    def test_fresh_db_reaches_latest_version(self) -> None:
        with _make_store() as store:
            expected = VERSIONS[-1]
            self.assertEqual(store.schema_version(), expected)


class IdempotencyTests(unittest.TestCase):
    """initialize() and migrate() called multiple times must not raise or duplicate records."""

    def test_initialize_twice_is_idempotent(self) -> None:
        with ForemanStore(":memory:") as store:
            store.upgrade()
            version_after_first = store.schema_version()
            store.upgrade()
            version_after_second = store.schema_version()
            self.assertEqual(version_after_first, version_after_second)

    def test_migrate_on_up_to_date_db_returns_empty_list(self) -> None:
        with _make_store() as store:
            applied = store.migrate()
            self.assertEqual(applied, [])

    def test_schema_migrations_rows_not_duplicated_on_second_initialize(self) -> None:
        with ForemanStore(":memory:") as store:
            store.upgrade()
            store.upgrade()
            row = store._connection.execute(
                "SELECT COUNT(*) AS n FROM schema_migrations"
            ).fetchone()
            self.assertEqual(int(row["n"]), len(POSTGRES_MIGRATIONS))

    def test_initialize_is_idempotent_on_file_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "foreman.db"
            with ForemanStore(db_path) as store:
                store.upgrade()
                v1 = store.schema_version()
            with ForemanStore(db_path) as store:
                store.upgrade()
                v2 = store.schema_version()
            self.assertEqual(v1, v2)


class IncrementalUpgradeTests(unittest.TestCase):
    """A database that only has older migrations applied must be upgraded correctly."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = ForemanStore(Path(self._temp.name) / "foreman.db")
        self.addCleanup(self.store.close)
        # Only the ledger: no migration has run.
        self.store._connection.executescript(_LEDGER_DDL)

    def test_schema_version_zero_before_any_migration(self) -> None:
        self.assertEqual(self.store.schema_version(), 0)

    def test_migrate_returns_applied_version_numbers(self) -> None:
        self.assertEqual(self.store.migrate(), VERSIONS)

    def test_a_database_at_the_baseline_is_upgraded_to_latest(self) -> None:
        baseline = [m for m in POSTGRES_MIGRATIONS if m[0] <= POSTGRES_BASELINE_VERSION]
        self.assertEqual(self.store.migrate(baseline), [POSTGRES_BASELINE_VERSION])
        self.assertEqual(self.store.schema_version(), POSTGRES_BASELINE_VERSION)
        applied = self.store.migrate()
        self.assertEqual(applied, [v for v in VERSIONS if v > POSTGRES_BASELINE_VERSION])
        self.assertEqual(self.store.schema_version(), VERSIONS[-1])


class SchemaVersionTests(unittest.TestCase):
    """schema_version() must accurately reflect the highest applied migration."""

    def test_schema_version_equals_max_migration_version_after_fresh_install(self) -> None:
        with _make_store() as store:
            expected = VERSIONS[-1]
            self.assertEqual(store.schema_version(), expected)

    def test_schema_version_recorded_in_schema_migrations_table(self) -> None:
        with _make_store() as store:
            v = store.schema_version()
            row = store._connection.execute(
                "SELECT version FROM schema_migrations WHERE version = %s", (v,)
            ).fetchone()
            self.assertIsNotNone(row)

    def test_applied_at_column_is_iso8601(self) -> None:
        with _make_store() as store:
            rows = store._connection.execute(
                "SELECT applied_at FROM schema_migrations"
            ).fetchall()
            self.assertGreater(len(rows), 0)
            for row in rows:
                applied_at = row["applied_at"]
                self.assertIn("T", applied_at, f"applied_at not ISO 8601: {applied_at!r}")


class VocabularyGuardTests(unittest.TestCase):
    """The database refuses statuses and types Foreman lacks."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = ForemanStore(Path(self._temp.name) / "foreman.db")
        self.addCleanup(self.store.close)
        self.store.upgrade()
        self.store.save_project(
            Project(id="p1", name="P", repo_path=self._temp.name, workflow_id="development")
        )
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T"))

    def _execute(self, sql: str, params: tuple = ()) -> None:
        connection = self.store._connection
        try:
            connection.execute(sql, params)
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    def _refusal(self, column: str) -> str:
        """What the database says of a value outside ``table.column``'s vocabulary: the CHECK is named for it."""

        return column.replace(".", "_") + "_check"

    def test_an_unknown_task_status_is_refused_on_update_and_insert(self) -> None:
        with self.assertRaises(INTEGRITY_ERRORS) as caught:
            self._execute("UPDATE tasks SET status = 'finished' WHERE id = 't1'")
        self.assertIn(self._refusal("tasks.status"), str(caught.exception))

        with self.assertRaises(INTEGRITY_ERRORS):
            self.store.save_task(
                Task(id="t2", sprint_id="s1", project_id="p1", title="T", status="doing")  # type: ignore[arg-type]
            )
        self.assertIsNone(self.store.get_task("t2"))
        self.assertEqual(self.store.get_task("t1").status, "todo")

    def test_unknown_task_type_sprint_status_run_status_and_autonomy_are_refused(self) -> None:
        cases = (
            ("UPDATE tasks SET task_type = 'bug' WHERE id = 't1'", "tasks.task_type"),
            ("UPDATE sprints SET status = 'done' WHERE id = 's1'", "sprints.status"),
            ("UPDATE projects SET autonomy_level = 'full' WHERE id = 'p1'", "projects.autonomy_level"),
        )
        for sql, column in cases:
            with self.subTest(column=column):
                with self.assertRaises(INTEGRITY_ERRORS) as caught:
                    self._execute(sql)
                self.assertIn(self._refusal(column), str(caught.exception))

        with self.assertRaises(INTEGRITY_ERRORS) as caught:
            self.store.save_run(
                Run(
                    id="r1",
                    task_id="t1",
                    project_id="p1",
                    role_id="developer",
                    workflow_step="develop",
                    agent_backend="claude_code",
                    status="blocked",  # type: ignore[arg-type]
                )
            )
        self.assertIn(self._refusal("runs.status"), str(caught.exception))

    def test_every_value_in_the_models_vocabulary_is_accepted(self) -> None:
        for status in TASK_STATUSES:
            self._execute("UPDATE tasks SET status = %s WHERE id = 't1'", (status,))
        for task_type in TASK_TYPES:
            self._execute("UPDATE tasks SET task_type = %s WHERE id = 't1'", (task_type,))
        for status in SPRINT_STATUSES:
            self._execute("UPDATE sprints SET status = %s WHERE id = 's1'", (status,))
        for level in AUTONOMY_LEVELS:
            self._execute("UPDATE projects SET autonomy_level = %s WHERE id = 'p1'", (level,))
        self.store.save_run(
            Run(
                id="r1",
                task_id="t1",
                project_id="p1",
                role_id="developer",
                workflow_step="develop",
                agent_backend="claude_code",
            )
        )
        for status in RUN_STATUSES:
            self._execute("UPDATE runs SET status = %s WHERE id = 'r1'", (status,))

if __name__ == "__main__":
    unittest.main()
