"""A review's own copy of the database: this project's rows, and no credentials.

A review's sandbox cannot reach the live database, and its screenshot script
serves the dashboard from one. ``make_review_copy`` gives it a database of its
own, on whichever engine the store runs:

- SQLite: a snapshot (the backup API, never the live file) at ``live.db``.
- Postgres: a database and a role made for this review, holding the same rows
  and nothing else; ``live.url`` holds its address. The role owns that
  database alone and has a password made for it, so the review never gets the
  server's credentials. ``drop`` removes both when the step ends.

Either way another project's rows are taken out, and so is every table that
holds a credential, a destination, a conversation or a lease
(``TABLES_EMPTIED_IN_A_COPY``). Only ``foreman/store`` imports the drivers.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .dialect import handed_out_address, is_database_address

#: Tables a review's copy never carries, whatever the project: credentials,
#: where notifications go and what they said, the manager's conversations
#: (which can hold anything the operator typed), engine leases.
TABLES_EMPTIED_IN_A_COPY: tuple[str, ...] = (
    "api_tokens",
    "notification_destinations",
    "notification_deliveries",
    "meta_sessions",
    "meta_turns",
    "leases",
)

#: Where a copy is written in the directory it is given (``.review/``).
SQLITE_COPY_FILE = "live.db"
POSTGRES_COPY_FILE = "live.url"

#: The migration ledger: the copy's own is made by migrating it, not copied.
_LEDGER = "schema_migrations"
_BATCH = 500


@dataclass
class ReviewCopy:
    """A copy that has been made: where it is, and how to remove it."""

    #: A SQLite path or a ``postgresql://`` address of the copy.
    location: str
    #: The file the location was written to.
    file: Path
    _admin: str | None = None
    _database: str = ""
    _role: str = ""

    def drop(self) -> None:
        """Remove the copy. Safe to call twice, and when part of it never existed."""

        self.file.unlink(missing_ok=True)
        if self._admin is None:
            return
        _drop_postgres(self._admin, self._database, self._role)


def make_review_copy(store: object, project_id: str | None, directory: Path) -> ReviewCopy | None:
    """A copy of ``store``'s database with only ``project_id``'s rows, or None if it cannot be made.

    ``project_id`` None keeps every project (a person's own preview of their
    database); the tables above are emptied all the same. Nothing is left
    behind when the copy fails.
    """

    location = getattr(store, "location", "")
    if not location or location == ":memory:":
        return None
    directory.mkdir(parents=True, exist_ok=True)
    if is_database_address(location):
        return _postgres_copy(location, project_id, directory / POSTGRES_COPY_FILE)
    if not Path(location).is_file():
        return None
    return _sqlite_copy(Path(location), project_id, directory / SQLITE_COPY_FILE)


def backup_database(source: Path, target: Path) -> None:
    """A SQLite file copied whole (a snapshot, read-only on the source)."""

    target.unlink(missing_ok=True)
    # ``closing``: a connection's own ``with`` commits but stays open, and an
    # open one locks the copy for what follows.
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as src, closing(
        sqlite3.connect(target)
    ) as dst:
        src.backup(dst)


# --- SQLite ---


def _sqlite_copy(source: Path, project_id: str | None, target: Path) -> ReviewCopy | None:
    try:
        backup_database(source, target)
        keep_only_project(target, project_id)
    except sqlite3.Error:
        target.unlink(missing_ok=True)
        return None
    return ReviewCopy(location=str(target), file=target)


def keep_only_project(path: Path, project_id: str | None) -> None:
    """Take every other project's rows, and the emptied tables' rows, out of the SQLite file at ``path``."""

    with closing(sqlite3.connect(path)) as copy:
        copy.execute("PRAGMA foreign_keys = OFF")
        tables = [
            row[0]
            for row in copy.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for table in tables:
            columns = {row[1] for row in copy.execute(f'PRAGMA table_info("{table}")')}
            if table in TABLES_EMPTIED_IN_A_COPY:
                copy.execute(f'DELETE FROM "{table}"')
            elif project_id is None:
                continue
            elif table == "projects":
                copy.execute('DELETE FROM "projects" WHERE id != ?', (project_id,))
            elif "project_id" in columns:
                copy.execute(f'DELETE FROM "{table}" WHERE project_id IS NOT ? ', (project_id,))
        copy.commit()
    # Outside a transaction: deleted rows stay in free pages until a vacuum.
    # The copy is a WAL database like its source; out of WAL first, or the
    # vacuumed pages sit in the -wal file and the old ones in the main file.
    copy = sqlite3.connect(path, isolation_level=None)
    try:
        copy.execute("PRAGMA journal_mode = DELETE")
        copy.execute("VACUUM")
    finally:
        copy.close()


# --- Postgres ---


def _with_login(address: str, user: str, password: str, database: str) -> str:
    """The review copy's address: the live one's server and options, the copy's own login."""

    return handed_out_address(address, user, password, database=database)


def _postgres_copy(address: str, project_id: str | None, target: Path) -> ReviewCopy | None:
    from .postgres import PostgresConnection

    token = secrets.token_hex(6)
    database = role = f"foreman_review_{token}"
    password = secrets.token_hex(24)
    copy_address = _with_login(address, role, password, database)
    copy = ReviewCopy(location=copy_address, file=target, _admin=address, _database=database, _role=role)
    source = None
    admin = None
    try:
        admin = PostgresConnection(address)
        # Names and password are hex made here: safe to write into the statements.
        admin.execute(f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE")
        # The creator joins the role to give it a database (needed before Postgres 16 without superuser).
        try:
            admin.execute(f'GRANT "{role}" TO CURRENT_USER')
        except Exception:  # noqa: BLE001 - already allowed, or not needed
            pass
        # Byte order, as SQLite sorts text (docs/guide/moving-the-store-to-postgres.md).
        admin.execute(
            f'CREATE DATABASE "{database}" OWNER "{role}" TEMPLATE template0 '
            "ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'"
        )
        admin.execute(f'REVOKE ALL ON DATABASE "{database}" FROM PUBLIC')
        admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO "{role}"')
        from . import ForemanStore

        # The schema is made by the migrations, as the live one was, as the review's own role.
        with ForemanStore(copy_address) as fresh:
            fresh.initialize()
        source = PostgresConnection(address)
        source.execute("SET default_transaction_read_only = on")
        target_connection = PostgresConnection(copy_address)
        try:
            _copy_rows(source, target_connection, project_id)
            target_connection.commit()
        finally:
            target_connection.close()
        # Created 0600: the address holds the copy's password.
        target.unlink(missing_ok=True)
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(copy_address + "\n")
    except Exception:  # noqa: BLE001 - the review runs without a copy; nothing is left of this one
        copy.drop()
        return None
    finally:
        if source is not None:
            source.close()
        if admin is not None:
            admin.close()
    return copy


def _tables_in_dependency_order(source) -> list[str]:
    tables = [
        row[0]
        for row in source.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
        ).fetchall()
    ]
    depends: dict[str, set[str]] = {name: set() for name in tables}
    for child, parent in source.execute(
        "SELECT c.conrelid::regclass::text, c.confrelid::regclass::text "
        "FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "WHERE c.contype = 'f' AND n.nspname = 'public'"
    ).fetchall():
        child, parent = child.strip('"'), parent.strip('"')
        if child != parent and child in depends and parent in depends:
            depends[child].add(parent)
    ordered: list[str] = []
    remaining = dict(depends)
    while remaining:
        ready = sorted(name for name, needs in remaining.items() if needs <= set(ordered))
        if not ready:  # a cycle: take the rest as they are
            ready = sorted(remaining)
        for name in ready:
            ordered.append(name)
            del remaining[name]
    return ordered


def _columns(connection, table: str) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = ? ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    ]


def _copy_rows(source, target, project_id: str | None) -> None:
    for table in _tables_in_dependency_order(source):
        if table == _LEDGER or table in TABLES_EMPTIED_IN_A_COPY:
            continue
        wanted = _columns(source, table)
        columns = [name for name in _columns(target, table) if name in wanted]
        if not columns:
            continue
        where, params = "", ()
        if project_id is not None:
            if table == "projects":
                where, params = " WHERE id = ?", (project_id,)
            elif "project_id" in columns:
                where, params = " WHERE project_id = ?", (project_id,)
        listed = ", ".join(f'"{name}"' for name in columns)
        insert = f'INSERT INTO "{table}" ({listed}) VALUES ({", ".join("?" for _ in columns)})'
        cursor = source.execute(f'SELECT {listed} FROM "{table}"{where}', params)
        while True:
            batch = cursor.fetchmany(_BATCH)
            if not batch:
                break
            target.executemany(insert, [tuple(row) for row in batch])


def _drop_postgres(address: str, database: str, role: str) -> None:
    from .postgres import PostgresConnection

    try:
        admin = PostgresConnection(address)
    except Exception:  # noqa: BLE001 - the server is gone; nothing to drop
        return
    try:
        admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        admin.execute(f'DROP ROLE IF EXISTS "{role}"')
    except Exception:  # noqa: BLE001 - reported by the caller's logs; never fails a step
        pass
    finally:
        admin.close()
