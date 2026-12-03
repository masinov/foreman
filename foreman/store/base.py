"""The connection, the write helper and the schema: what every store part shares."""

from __future__ import annotations

import functools
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence, TypeVar

from ..domain.errors import FencedWriteError, ForemanError
from .dialect import (
    MIGRATION_ADVISORY_LOCK,
    POSTGRES,
    SQLITE,
    Dialect,
    is_database_address,
    sqlite_clock,
)

#: Lease resource type for the per-project engine lock. Defined here rather
#: than imported from ``foreman.engine.lock`` because that module imports the
#: store; the string is the schema-level contract both sides agree on.
ENGINE_RESOURCE_TYPE = "engine"


_PRUNE_PROTECTED_TASK_STATUSES = ("blocked", "in_progress")


_T = TypeVar("_T")
_S = TypeVar("_S", bound="StoreBase")


#: The names of byte-order collation: ``C`` and its synonym.
_BYTE_ORDER = ("C", "POSIX")


class MigrationError(ForemanError):
    """Raised when a schema migration fails; the database is left unchanged."""


class SchemaVersionError(ForemanError):
    """Raised when the database's schema version is not the code's."""


def _split_sql_statements(sql: str) -> list[str]:
    """Split a migration script into individual statements.

    Uses ``sqlite3.complete_statement`` so semicolons inside comments or string
    literals do not split a statement. Chunks that contain only comments and
    whitespace are dropped.
    """

    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines():
        buffer.append(line)
        candidate = "\n".join(buffer)
        if sqlite3.complete_statement(candidate):
            if _has_sql_content(candidate):
                statements.append(candidate.strip())
            buffer = []
    leftover = "\n".join(buffer)
    if _has_sql_content(leftover):
        statements.append(leftover.strip())
    return statements


def _has_sql_content(chunk: str) -> bool:
    for line in chunk.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("--"):
            return True
    return False


def _is_locked_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "database is locked" in message or "database table is locked" in message


#: SQLite's ledger table; tests that build an old database by hand run it.
_SCHEMA_MIGRATIONS_DDL = SQLITE.ledger_ddl


#: SQLSTATEs Postgres reports for a lock wait that timed out, a deadlock and a
#: serialization failure: each is retried as SQLite's "database is locked" is.
_RETRYABLE_SQLSTATES = frozenset({"55P03", "40P01", "40001"})


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, sqlite3.OperationalError):
        return _is_locked_error(exc)
    return getattr(exc, "sqlstate", None) in _RETRYABLE_SQLSTATES


def _retry_when_locked(attempt_write: Callable[[], _T], retries: int) -> _T:
    """Call ``attempt_write``, replaying it when another process holds the lock."""

    attempt = 0
    while True:
        try:
            return attempt_write()
        except Exception as exc:
            if not _is_retryable(exc) or attempt >= retries:
                raise
            attempt += 1
            time.sleep(min(0.05 * (2**attempt), 1.0))


def retried_on_lock(method: Callable[..., _T]) -> Callable[..., _T]:
    """Give a store method that writes the same lock handling as ``_write``.

    For methods that open their own ``with self._connection`` transaction
    (they read, decide and write inside it). The whole method is replayed
    after a lock error, so it must hold exactly one transaction and compute
    anything it needs afresh on each call.
    """

    @functools.wraps(method)
    def wrapper(self: "StoreBase", *args: Any, **kwargs: Any) -> _T:
        return _retry_when_locked(lambda: method(self, *args, **kwargs), self._write_retries)

    return wrapper


class _Connection:
    """The store's SQLite connection, able to hold one transaction open.

    Store methods write inside ``with self._connection:``, which commits when
    the block ends. Outside ``StoreBase.atomic`` that is what happens. Inside
    it, those blocks join the open transaction instead: nothing commits until
    ``atomic`` does, and an error anywhere rolls all of it back. Everything
    else is the ``sqlite3.Connection``.
    """

    __slots__ = ("_raw", "_atomic")

    def __init__(self, raw: sqlite3.Connection) -> None:
        object.__setattr__(self, "_raw", raw)
        object.__setattr__(self, "_atomic", False)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._raw, name, value)

    def __enter__(self) -> sqlite3.Connection:
        if self._atomic:
            return self._raw
        return self._raw.__enter__()

    def __exit__(self, *exc_info: object) -> bool:
        if self._atomic:
            # The enclosing atomic block commits or rolls back.
            return False
        return bool(self._raw.__exit__(*exc_info))


class StoreBase:
    """One connection, SQLite or Postgres, with safe writes and schema migrations.

    The connection is the seam of ADR-0047 §2 while both engines run: a
    ``postgresql://`` address opens Postgres, anything else is a SQLite path.
    What differs between them is in ``dialect`` and ``postgres``, not in the
    store's modules.
    """

    #: The engine's statements; SQLite unless the store was opened on an address.
    _dialect: Dialect = SQLITE
    #: The Postgres address, kept for the listener's own connection.
    _address: str = ""
    #: The listener behind ``data_version`` on Postgres, opened when first asked.
    _version_watcher: Any = None
    #: Default wait for a busy database before a write attempt fails.
    DEFAULT_BUSY_TIMEOUT_SECONDS = 30.0
    #: Retries for hot writes after the busy timeout expires.
    DEFAULT_WRITE_RETRIES = 5
    _PRUNE_TERMINAL_RUN_STATUSES: tuple[str, ...] = (
        "completed",
        "failed",
        "killed",
        "timeout",
    )

    def __init__(
        self,
        db_path: str | Path,
        *,
        busy_timeout_seconds: float = DEFAULT_BUSY_TIMEOUT_SECONDS,
        write_retries: int = DEFAULT_WRITE_RETRIES,
        shared_pool: bool = False,
    ) -> None:
        # ``shared_pool``: on Postgres, borrow connections from the process's
        # one pool for this address (the dashboard's, a store for each request)
        # instead of opening a pool of this store's own.
        self._task_fences: dict[str, tuple[str, int]] = {}
        self._busy_timeout_seconds = float(busy_timeout_seconds)
        self._write_retries = max(0, int(write_retries))
        if is_database_address(str(db_path)):
            from .postgres import PostgresConnection, redacted_address

            self._dialect = POSTGRES
            self._address = str(db_path).strip()
            # What is shown never carries the password.
            self.db_path = redacted_address(str(db_path).strip())
            self._connection: Any = _Connection(
                PostgresConnection(
                    str(db_path).strip(), self._busy_timeout_seconds, shared=shared_pool
                )
            )
            return
        self._dialect = SQLITE
        if str(db_path) == ":memory:":
            self.db_path = ":memory:"
        else:
            path = Path(db_path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = str(path)
        self._connection = _Connection(
            sqlite3.connect(self.db_path, timeout=self._busy_timeout_seconds)
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.create_function("foreman_clock", 0, sqlite_clock)
        self._connection.create_function("foreman_clock", 1, sqlite_clock)
        self._connection.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self._configure_file_database()

    def fence_task(self, project_id: str, task_id: str, fencing_token: int) -> None:
        """Guard every write this store makes for a task by the lease the caller holds.

        From now on this store's events, runs and task saves that name the task
        are written only while the lease with this fencing number is the
        task's active, unlapsed one (see :meth:`check_task_fence`). The engine
        fences a task when it takes the lease and lifts it when it lets it go.
        """

        self._task_fences[task_id] = (project_id, int(fencing_token))

    def unfence_task(self, task_id: str) -> None:
        """Lift the guard :meth:`fence_task` set; writes for the task are unguarded again."""

        self._task_fences.pop(task_id, None)

    def check_task_fence(self, connection: Any, task_id: str | None) -> None:
        """Refuse, with ``FencedWriteError``, a write for a fenced task that its lease no longer covers.

        Must run inside a transaction that already holds the writer lock: a
        write goes through :meth:`_write_immediate` (``BEGIN IMMEDIATE`` on
        SQLite, ``BEGIN`` and the advisory writer lock on Postgres) before it
        calls this. A check made before the transaction begins would take its
        ``FOR SHARE`` in autocommit and release it at once. A task this store
        has not fenced is not checked.
        """

        fence = self._task_fences.get(task_id) if task_id else None
        if fence is not None:
            self._hold_task_lease(connection, fence[0], str(task_id), fence[1])

    def assert_task_fence(self, task_id: str | None) -> None:
        """Check a fenced task's lease now, for an action that is not a database write (a merge)."""

        if task_id and task_id in self._task_fences:
            self._write_immediate(lambda connection: self.check_task_fence(connection, task_id))

    def _hold_task_lease(
        self, connection: Any, project_id: str, task_id: str, fencing_token: int
    ) -> None:
        """Lock the writer's lease against a takeover and require it to be live.

        The lease must be the task's active one, with this number and an expiry
        not yet passed on the database's clock. Its row is locked (``FOR SHARE``
        on Postgres, the writer lock on SQLite) until the write commits, so
        the other engine's expiry of it waits for the commit and the check
        cannot go stale before the write lands. A holder whose lease lapsed,
        taken over or not, is refused.
        """

        held = connection.execute(
            f"""
            SELECT 1 FROM leases
            WHERE project_id = ? AND resource_type = 'task' AND resource_id = ?
              AND status = 'active' AND fencing_token = ?
              AND expires_at >= {self._dialect.clock_now} {self._dialect.lock_share}
            """,
            (project_id, task_id, fencing_token),
        ).fetchall()
        if held:
            return
        newest = connection.execute(
            """
            SELECT MAX(fencing_token) AS newest FROM leases
            WHERE project_id = ? AND resource_type = 'task' AND resource_id = ?
            """,
            (project_id, task_id),
        ).fetchone()["newest"]
        if newest is not None and newest > fencing_token:
            raise FencedWriteError(
                f"Task {task_id!r} is held under lease {newest}; this write was "
                f"made under lease {fencing_token} and is refused."
            )
        raise FencedWriteError(
            f"Lease {fencing_token} on task {task_id!r} has lapsed or been released; "
            "this write was made under it and is refused."
        )

    @property
    def location(self) -> str:
        """What another connection opens to reach this database: a path, or the full address.

        ``db_path`` is for showing: on Postgres it hides the password. A process
        started to use the same database (a resident engine, a manager's
        session) is given this.
        """

        return self._address or self.db_path

    def _configure_file_database(self) -> None:
        """Configure a file-backed database for multi-process sharing.

        The engine, the dashboard, and the CLI all open the same file. WAL mode
        lets readers proceed while a writer commits, and ``synchronous=NORMAL``
        keeps WAL durable across process crashes without an fsync per commit.
        Failures (read-only media, unsupported filesystems) fall back to the
        default journal silently; correctness does not depend on WAL.
        """

        try:
            self._connection.execute("PRAGMA journal_mode = WAL").fetchone()
            self._connection.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.OperationalError:
            pass

    def _write(self, operation: Callable[[sqlite3.Connection], _T]) -> _T:
        """Run one write transaction, retrying when another process holds the lock.

        ``operation`` runs inside ``with self._connection`` so it commits on
        success and rolls back on any exception. A lock error after the busy
        timeout is retried with a short backoff; the whole operation is
        replayed, so callers must not rely on side effects from a failed
        attempt.
        """

        def transaction() -> _T:
            with self._connection:
                return operation(self._connection)

        return _retry_when_locked(transaction, self._write_retries)

    def _write_immediate(self, operation: Callable[[sqlite3.Connection], _T]) -> _T:
        """Run a read-modify-write operation under an immediate SQLite write lock.

        Joins an enclosing :meth:`atomic` block; otherwise opens a single
        ``BEGIN IMMEDIATE`` transaction so reads inside ``operation`` cannot
        be interleaved with another writer before the update commits.
        """

        if self._connection._atomic:
            return operation(self._connection)

        def transaction() -> _T:
            with self.atomic():
                return operation(self._connection)

        return _retry_when_locked(transaction, self._write_retries)

    @contextmanager
    def atomic(self, *, commit: bool = True) -> Iterator[None]:
        """Hold one write transaction open across several store calls.

        Every store write inside the block joins one ``BEGIN IMMEDIATE``
        transaction, so the block commits whole or not at all. An exception
        rolls it back and propagates. With ``commit=False`` it is always
        rolled back: a dry run that sees its own writes and leaves nothing.
        Blocks do not nest.
        """

        connection = self._connection
        if connection._atomic:
            raise RuntimeError("atomic() blocks do not nest.")
        if connection.in_transaction:
            connection.commit()
        _retry_when_locked(
            lambda: connection.execute(self._dialect.begin_write), self._write_retries
        )
        object.__setattr__(connection, "_atomic", True)
        try:
            yield
        except BaseException:
            connection.rollback()
            raise
        else:
            if commit:
                try:
                    connection.commit()
                except BaseException:
                    # A commit that fails (a full disk) leaves the transaction
                    # open: what it held must not be committed by a later
                    # write, beside a record that it failed.
                    connection.rollback()
                    raise
            else:
                connection.rollback()
        finally:
            object.__setattr__(connection, "_atomic", False)

    def __enter__(self: _S) -> _S:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def watch_changes(self) -> Any:
        """A watcher a stream or a loop waits on: ``wait(timeout)`` is True when it should read.

        On SQLite it watches ``data_version``; on Postgres it listens, on its
        own direct connection, for the doorbell every committed write rings,
        and says "read" now and then without one (``changes.py``). Close it
        when done.
        """

        from .changes import PostgresChangeWatcher, SqliteChangeWatcher

        if self._dialect is POSTGRES:
            return PostgresChangeWatcher(self._address)
        return SqliteChangeWatcher(self.db_path, self.data_version)

    def close(self) -> None:
        """Close the underlying connection, and the listener if one was opened."""

        if self._version_watcher is not None:
            self._version_watcher.close()
            self._version_watcher = None
        self._connection.close()

    def initialize(self) -> list[int]:
        """Open the database for use; create it if it is new, never migrate it.

        A new, empty database is created at the latest schema version and the
        migrations applied are returned. An existing database at any other
        version is refused with ``SchemaVersionError`` and left unchanged:
        migrating is a deploy step that only ``foreman db migrate`` does
        (``upgrade``). A database at the latest version returns an empty list.
        """

        self._check_collation()
        if self._is_new_database():
            return self.upgrade()
        self.check_schema()
        self._backfill_task_keys()
        return []

    def upgrade(self) -> list[int]:
        """Apply the pending migrations: what ``foreman db migrate`` does.

        The only path that changes the schema of an existing database. A
        database newer than this code is refused, as ``check_schema`` says.
        """

        self._check_collation()
        self._refuse_newer_schema()
        with self._connection:
            self._connection.executescript(self._dialect.ledger_ddl)
        applied = self.migrate()
        self._backfill_task_keys()
        return applied

    def _check_collation(self) -> None:
        """Refuse a Postgres database that does not sort and fold text by bytes.

        SQLite orders text by bytes and folds case for ASCII only. The store's
        queries, ties broken by ``id`` and ``ILIKE`` rest on that, and a locale
        (``en_US.UTF-8``) orders and folds differently. A database's collation
        is fixed when it is created, so a wrong one is refused, with the
        statement that makes a right one. SQLite has nothing to check.
        """

        if self._dialect is SQLITE:
            return
        row = self._connection.execute(
            "SELECT datcollate, datctype FROM pg_database WHERE datname = current_database()"
        ).fetchone()
        if row is None or (row["datcollate"] in _BYTE_ORDER and row["datctype"] in _BYTE_ORDER):
            return
        raise SchemaVersionError(
            f"The database sorts text by {row['datcollate']!r} and classes characters by "
            f"{row['datctype']!r}, not by bytes ('C'): ids and text would order and match "
            "differently than the store expects. A collation is set when a database is "
            "created: create it with `CREATE DATABASE foreman TEMPLATE template0 "
            "ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'`."
        )

    def _is_new_database(self) -> bool:
        """True for a file with no tables of any kind, or only an empty ledger."""

        rows = self._connection.execute(self._dialect.list_tables).fetchall()
        names = {row["name"] for row in rows}
        if not names:
            return True
        return names == {"schema_migrations"} and self.schema_version() == 0

    def _refuse_newer_schema(self) -> None:
        latest = self.latest_schema_version()
        found = self.schema_version()
        if found > latest:
            self.check_schema()

    def _table_names(self) -> set[str]:
        rows = self._connection.execute(self._dialect.list_tables).fetchall()
        return {row["name"] for row in rows}

    def latest_schema_version(self) -> int:
        """The newest schema version this Foreman has a migration for, on this engine."""

        return max((v for v, _, _ in self._dialect.migrations), default=0)

    def migration_descriptions(self) -> dict[int, str]:
        """What each migration of this engine does, by version."""

        return {v: description for v, description, _ in self._dialect.migrations}

    def schema_version(self) -> int:
        """Return the highest migration version applied to this database, or 0."""

        if "schema_migrations" not in self._table_names():
            return 0
        row = self._connection.execute(
            "SELECT MAX(version) AS v FROM schema_migrations"
        ).fetchone()
        if row is None or row["v"] is None:
            return 0
        return int(row["v"])

    def check_schema(self) -> None:
        """Raise ``SchemaVersionError`` unless the schema is the code's version.

        For a process that must not migrate on its own (the worker, the
        dashboard): an older or newer database is refused with the command
        to run, not left to fail later on a missing column.
        """

        self._check_collation()
        latest = self.latest_schema_version()
        found = self.schema_version()
        if found < latest:
            raise SchemaVersionError(
                f"The database is at schema version {found}, older than this "
                f"Foreman's version {latest}. Run `foreman db migrate` first."
            )
        if found > latest:
            raise SchemaVersionError(
                f"The database is at schema version {found}, newer than this "
                f"Foreman's version {latest}. Upgrade Foreman; `foreman db "
                "migrate` cannot take a database back."
            )

    def data_version(self) -> int:
        """A number that changes when something has been committed to the database.

        On SQLite it is ``PRAGMA data_version``: it changes whenever *another*
        connection commits. On Postgres it moves when a notice of a committed
        write has reached this store's listener (any connection's, this one's
        too). A reader holding its own connection (a stream or watch loop) can
        poll this cheaply and skip its expensive query when nothing has changed
        since the last tick.
        """

        if self._dialect is not SQLITE:
            if self._version_watcher is None:
                from .changes import PostgresChangeWatcher

                self._version_watcher = PostgresChangeWatcher(self._address)
            return self._version_watcher.version()
        row = self._connection.execute("PRAGMA data_version").fetchone()
        if row is None:
            return 0
        return int(row[0])

    def migrate(
        self,
        migrations: Sequence[tuple[int, str, str]] | None = None,
    ) -> list[int]:
        """Apply all unapplied migrations in version order.

        Each migration's statements and its ledger row are applied inside one
        ``BEGIN IMMEDIATE`` transaction: a failure rolls the whole migration
        back and raises ``MigrationError``. The ledger is re-checked inside
        the transaction so two processes migrating concurrently cannot apply
        the same version twice.

        Returns the list of version numbers that were applied in this call.
        Calling migrate() on an up-to-date database is a no-op that returns an
        empty list.
        """

        entries = sorted(
            self._dialect.migrations if migrations is None else migrations, key=lambda m: m[0]
        )
        current = self.schema_version()
        applied: list[int] = []
        now = datetime.now(timezone.utc).isoformat()
        connection = self._connection

        for version, description, sql in entries:
            if version <= current:
                continue
            if connection.in_transaction:
                connection.commit()
            code = self._dialect.python_migrations.get(version) if migrations is None else None
            if code is not None:
                # Cannot be changed inside a transaction. Off, so a table the
                # step rebuilds does not cascade to the tables that refer to it.
                connection.execute("PRAGMA foreign_keys = OFF")
            try:
                if self._apply_migration(version, description, sql, code, now):
                    applied.append(version)
            finally:
                if code is not None:
                    connection.execute("PRAGMA foreign_keys = ON")

        return applied

    def _apply_migration(self, version, description, sql, code, now) -> bool:
        """Apply one migration in its own transaction; False if already applied."""

        connection = self._connection
        connection.execute(self._dialect.begin_write)
        try:
            if self._dialect is POSTGRES:
                # Held to the end of the transaction: one process migrates at a time.
                connection.execute("SELECT pg_advisory_xact_lock(?)", (MIGRATION_ADVISORY_LOCK,))
            already = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = ?",
                (version,),
            ).fetchone()
            if already is not None:
                connection.rollback()
                return False
            if self._dialect is POSTGRES:
                # The whole script in one batch: a function body holds semicolons.
                connection.execute(sql)
            else:
                for statement in _split_sql_statements(sql):
                    connection.execute(statement)
            if code is not None:
                code(connection)
            connection.execute(
                "INSERT INTO schema_migrations (version, description, applied_at)"
                " VALUES (?, ?, ?)",
                (version, description, now),
            )
            connection.commit()
        except Exception as exc:
            connection.rollback()
            raise MigrationError(
                f"Migration {version} ({description}) failed and was rolled back: {exc}"
            ) from exc
        return True
