"""Migrations are a deploy step: no repair at open, and a version check at start."""

from __future__ import annotations

import argparse
import contextlib
import io
import tempfile
import unittest

from foreman.cli.common import EXIT_SCHEMA_REFUSED
from foreman.cli.engine import handle_dashboard, handle_serve
from foreman.store import ForemanStore, SchemaVersionError
from foreman.store.base import _LEDGER_DDL
from foreman.store.postgres_migrations import POSTGRES_BASELINE_VERSION, POSTGRES_MIGRATIONS
from sign_in_support import signed_in_dashboard_app

LATEST = max(m[0] for m in POSTGRES_MIGRATIONS)
#: What a database made by an earlier release holds: the baseline, and nothing after it.
BASELINE_ONLY = [m for m in POSTGRES_MIGRATIONS if m[0] <= POSTGRES_BASELINE_VERSION]


class DriftMigrationTests(unittest.TestCase):
    def test_store_has_no_repair_at_open(self) -> None:
        self.assertFalse(hasattr(ForemanStore, "_repair_known_schema_drift"))


class SchemaCheckTests(unittest.TestCase):
    def _db(self, *, older: bool = False, newer: bool = False) -> str:
        address = self.new_database(migrated=not older)
        with ForemanStore(address) as store:
            if older:
                store._connection.executescript(_LEDGER_DDL)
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
        return address

    def test_check_schema_both_directions(self) -> None:
        with ForemanStore(self._db()) as store:
            store.check_schema()
        with ForemanStore(self._db(older=True)) as store:
            with self.assertRaisesRegex(SchemaVersionError, "older.*foreman db migrate"):
                store.check_schema()
        with ForemanStore(self._db(newer=True)) as store:
            with self.assertRaisesRegex(SchemaVersionError, "newer.*foreman db migrate"):
                store.check_schema()

    def test_serve_and_dashboard_refuse_both_directions(self) -> None:
        for kind in ({"older": True}, {"newer": True}):
            with tempfile.TemporaryDirectory() as tmp:
                address = self._db(**kind)
                err = io.StringIO()
                with contextlib.chdir(tmp), contextlib.redirect_stderr(err):
                    serve = handle_serve(
                        argparse.Namespace(
                            db=address, project_id='x', poll_seconds=1.0, once=True, check=False
                        )
                    )
                self.assertEqual(serve, EXIT_SCHEMA_REFUSED)
                self.assertIn("foreman db migrate", err.getvalue())
                with self.assertRaises(SchemaVersionError):
                    signed_in_dashboard_app(address)
                self.assertEqual(
                    ForemanStore(address).schema_version(),
                    LATEST + 1 if kind.get("newer") else POSTGRES_BASELINE_VERSION,
                )

    def test_dashboard_command_prints_the_refusal(self) -> None:
        address = self._db(older=True)
        args = argparse.Namespace(
            db=address, host="127.0.0.1", port=0,
            frontend_mode="dist", frontend_dev_url=None, reload=False,
            allowed_origins=[], allow_remote_manager=False, plain_http_hosts=[],
        )
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(handle_dashboard(args), EXIT_SCHEMA_REFUSED)
        self.assertIn("foreman db migrate", err.getvalue())


if __name__ == "__main__":
    unittest.main()
