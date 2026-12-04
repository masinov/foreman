"""Migrations are a deploy step: no repair at open, and a version check at start."""

from __future__ import annotations

import argparse
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from foreman.api.app import create_dashboard_app
from foreman.cli.common import EXIT_SCHEMA_REFUSED
from foreman.cli.engine import handle_dashboard, handle_serve
from foreman.store import ForemanStore, SchemaVersionError
from foreman.store.base import _LEDGER_DDL
from foreman.store.postgres_migrations import POSTGRES_BASELINE_VERSION, POSTGRES_MIGRATIONS

LATEST = max(m[0] for m in POSTGRES_MIGRATIONS)
#: What a database made by an earlier release holds: the baseline, and nothing after it.
BASELINE_ONLY = [m for m in POSTGRES_MIGRATIONS if m[0] <= POSTGRES_BASELINE_VERSION]


class DriftMigrationTests(unittest.TestCase):
    def test_store_has_no_repair_at_open(self) -> None:
        self.assertFalse(hasattr(ForemanStore, "_repair_known_schema_drift"))


class SchemaCheckTests(unittest.TestCase):
    def _db(self, tmp: str, *, older: bool = False, newer: bool = False) -> str:
        path = str(Path(tmp) / "f.db")
        with ForemanStore(path) as store:
            store._connection.executescript(_LEDGER_DDL)
            if older:
                store.migrate(BASELINE_ONLY)
            else:
                store.initialize()
            if newer:
                store._connection.execute(
                    "INSERT INTO schema_migrations (version, description, applied_at)"
                    " VALUES (%s, 'future', 'now')",
                    (LATEST + 1,),
                )
                store._connection.commit()
        return path

    def test_check_schema_both_directions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ForemanStore(self._db(tmp)) as store:
                store.check_schema()
        with tempfile.TemporaryDirectory() as tmp:
            with ForemanStore(self._db(tmp, older=True)) as store:
                with self.assertRaisesRegex(SchemaVersionError, "older.*foreman db migrate"):
                    store.check_schema()
        with tempfile.TemporaryDirectory() as tmp:
            with ForemanStore(self._db(tmp, newer=True)) as store:
                with self.assertRaisesRegex(SchemaVersionError, "newer.*foreman db migrate"):
                    store.check_schema()

    def test_serve_and_dashboard_refuse_both_directions(self) -> None:
        for kind in ({"older": True}, {"newer": True}):
            with tempfile.TemporaryDirectory() as tmp:
                path = self._db(tmp, **kind)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    serve = handle_serve(
                        argparse.Namespace(db=path, project_id='x', poll_seconds=1.0, once=True)
                    )
                self.assertEqual(serve, EXIT_SCHEMA_REFUSED)
                self.assertIn("foreman db migrate", err.getvalue())
                with self.assertRaises(SchemaVersionError):
                    create_dashboard_app(path)
                self.assertEqual(
                    ForemanStore(path).schema_version(),
                    LATEST + 1 if kind.get("newer") else POSTGRES_BASELINE_VERSION,
                )

    def test_dashboard_command_prints_the_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._db(tmp, older=True)
            args = argparse.Namespace(
                db=path, token=None, token_file=None, host="127.0.0.1", port=0,
                frontend_mode="dist", frontend_dev_url=None, reload=False,
                allowed_origins=[], allow_insecure_network=False, allow_remote_manager=False,
            )
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(handle_dashboard(args), EXIT_SCHEMA_REFUSED)
            self.assertIn("foreman db migrate", err.getvalue())


if __name__ == "__main__":
    unittest.main()
