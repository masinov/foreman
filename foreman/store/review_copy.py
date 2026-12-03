"""A review's own copy of the database: this project's rows, and no credentials.

A review's sandbox cannot reach the live database, and its screenshot script
serves the dashboard from one. ``make_review_copy`` gives it a database of its
own, on whichever engine the store runs:

- SQLite: a snapshot (the backup API, never the live file) at ``live.db``.
- Postgres: a database and a role made for this review in a Postgres
  container of Foreman's own (``postgres_container.py``, the owner's decision of
  2026-12-03), never on the server the live database is on or any server named
  in the configuration. The copy holds the same rows and nothing else;
  ``live.url`` holds its address, which names a unix socket (the sandbox has no
  network) and is built here alone: no option of the live address reaches it.
  The role owns that database and can reach nothing else in the container.
  ``drop`` removes the role and database, and the container when the copy made it.

Either way another project's rows are taken out, and so is every table that
holds a credential, a destination, a conversation or a lease
(``TABLES_EMPTIED_IN_A_COPY``). Only ``foreman/store`` imports the drivers.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .dialect import is_database_address

logger = logging.getLogger(__name__)

#: Written beside a copy that could not be made, so the review is told and does not run silently without one.
COPY_FAILED_FILE = "copy-failed.txt"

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
    #: The directory of the unix socket a Postgres copy is reached through; the sandbox must read it.
    socket_dir: Path | None = None
    _container: Any = None
    _login: Any = None
    _owns_container: bool = False

    def drop(self) -> None:
        """Remove the copy. Safe to call twice, and when part of it never existed.

        Never raises: what cannot be removed is logged, with what is left on the server.
        """

        self.file.unlink(missing_ok=True)
        if self._container is None:
            return
        container, login, owns = self._container, self._login, self._owns_container
        self._container = None
        try:
            if login is not None:
                try:
                    container.drop(login)
                except Exception as error:  # noqa: BLE001
                    logger.warning(
                        "review copy: the role %s and its database were not dropped and can still log in: %s",
                        getattr(login, "role", login), error,
                    )
        finally:
            if owns:
                try:
                    container.release()
                except Exception as error:  # noqa: BLE001
                    logger.warning("review copy: its Postgres container was not removed: %s", error)


def copy_needs_a_container(store: object) -> bool:
    """Whether a copy of ``store`` is made in a Postgres container (a SQLite store's is a file, and needs none)."""

    return is_database_address(getattr(store, "location", "") or "")


def copy_failure(directory: Path) -> str | None:
    """Why the copy in ``directory`` was not made (what ``_report_failure`` wrote there), or None.

    What a step is told, and what the screenshot script says, when there is no database.
    """

    try:
        text = (directory / COPY_FAILED_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def make_review_copy(
    store: object,
    project_id: str | None,
    directory: Path,
    *,
    container_factory: Callable[[], Any] | None = None,
) -> ReviewCopy | None:
    """A copy of ``store``'s database with only ``project_id``'s rows, or None if it cannot be made.

    ``project_id`` None keeps every project (a person's own preview of their
    database); the tables above are emptied all the same. Nothing is left
    behind when the copy fails. A Postgres copy is made in a container of its
    own from ``container_factory`` (``PostgresContainer.private`` by default),
    removed with the copy.
    """

    location = getattr(store, "location", "")
    if not location or location == ":memory:":
        return None
    directory.mkdir(parents=True, exist_ok=True)
    # A failure written for an earlier copy is not this one's.
    (directory / COPY_FAILED_FILE).unlink(missing_ok=True)
    if is_database_address(location):
        return _postgres_copy(location, project_id, directory / POSTGRES_COPY_FILE, container_factory)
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


def _report_failure(directory: Path, error: BaseException) -> None:
    """Say that the copy was not made: in the log, and in a file the reviewer finds where the copy would be."""

    message = f"{type(error).__name__}: {error}"
    logger.warning("a review's database copy could not be made: %s", message)
    try:
        (directory / COPY_FAILED_FILE).write_text(
            "The review's database copy could not be made, so there is no database:\n" + message + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


# --- SQLite ---


def _sqlite_copy(source: Path, project_id: str | None, target: Path) -> ReviewCopy | None:
    try:
        backup_database(source, target)
        keep_only_project(target, project_id)
    except sqlite3.Error as error:
        target.unlink(missing_ok=True)
        _report_failure(target.parent, error)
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


def _postgres_copy(
    address: str, project_id: str | None, target: Path, container_factory: Callable[[], Any] | None
) -> ReviewCopy | None:
    from .postgres import PostgresConnection
    from .postgres_container import PostgresContainer

    copy = ReviewCopy(location="", file=target)
    source = None
    try:
        container = (container_factory or PostgresContainer.private)()
        copy._container = container
        # A shared container outlives the copy; a private one goes with it.
        copy._owns_container = bool(getattr(container, "is_private", True))
        container.ensure_running()
        # The role and database are the container's to make, in its own server;
        # the address is built from them, and from nothing of ``address``.
        login = container.create_database("review")
        copy._login = login
        copy.location = login.address
        copy.socket_dir = container.socket_dir
        from . import ForemanStore

        # The schema is made by the migrations, as the live one was, as the review's own role.
        with ForemanStore(login.address) as fresh:
            fresh.initialize()
        # Read only from its first statement, on every connection its pool makes.
        source = PostgresConnection(address, read_only=True)
        target_connection = PostgresConnection(login.address)
        try:
            # One moment for every table: a repeatable-read snapshot, read only.
            source.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            _copy_rows(source, target_connection, project_id, _store_schema(source))
            source.rollback()
            target_connection.commit()
        finally:
            target_connection.close()
        _write_private(target, copy.location + "\n")
    except BaseException as error:  # noqa: BLE001 - nothing is left of this copy, a shutdown included
        copy.drop()
        if not isinstance(error, Exception):
            raise
        _report_failure(target.parent, error)
        return None
    finally:
        if source is not None:
            source.close()
    return copy


def _write_private(target: Path, text: str) -> None:
    """``text`` in a file that is ``0600`` from its creation: it holds the copy's password."""

    target.unlink(missing_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def _store_schema(source) -> str:
    """The schema the store's tables are in on ``source``: where its search path finds the migration ledger.

    The store honours a ``search_path`` in the address's options, so ``public`` is
    not always where the tables are.
    """

    row = source.execute(
        "SELECT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.oid = to_regclass(?)",
        (_LEDGER,),
    ).fetchone()
    if row is None:
        raise RuntimeError(
            f"the database has no {_LEDGER} table in the schemas its search path names: it is not a Foreman store"
        )
    return row[0]


def _qualified(schema: str, table: str) -> str:
    return f'"{schema}"."{table}"'


def _tables_in_dependency_order(source, schema: str = "public") -> list[str]:
    tables = [
        row[0]
        for row in source.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = ? AND table_type = 'BASE TABLE' ORDER BY table_name",
            (schema,),
        ).fetchall()
    ]
    depends: dict[str, set[str]] = {name: set() for name in tables}
    for child, parent in source.execute(
        "SELECT c.conrelid::regclass::text, c.confrelid::regclass::text "
        "FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "WHERE c.contype = 'f' AND n.nspname = ?",
        (schema,),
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


def _columns(connection, table: str, schema: str = "public") -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
            (schema, table),
        ).fetchall()
    ]


def _copy_rows(source, target, project_id: str | None, schema: str = "public") -> None:
    for table in _tables_in_dependency_order(source, schema):
        if table == _LEDGER or table in TABLES_EMPTIED_IN_A_COPY:
            continue
        wanted = _columns(source, table, schema)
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
        cursor = source.execute(f'SELECT {listed} FROM {_qualified(schema, table)}{where}', params)
        own = _self_references(source, table, schema)
        if own:
            # A row may be stored before the row it points at: parents first.
            rows = _parents_first([tuple(row) for row in cursor.fetchall()], columns, own)
            for start in range(0, len(rows), _BATCH):
                target.executemany(insert, rows[start : start + _BATCH])
            continue
        while True:
            batch = cursor.fetchmany(_BATCH)
            if not batch:
                break
            target.executemany(insert, [tuple(row) for row in batch])


def _self_references(source, table: str, schema: str = "public") -> list[str]:
    """The columns of ``table`` that point at its own rows (``findings.duplicate_of``)."""

    names: list[str] = []
    for (attributes,) in source.execute(
        "SELECT ARRAY(SELECT a.attname FROM unnest(c.conkey) k JOIN pg_attribute a "
        "ON a.attrelid = c.conrelid AND a.attnum = k) FROM pg_constraint c "
        "WHERE c.contype = 'f' AND c.conrelid = c.confrelid AND c.conrelid = ?::regclass",
        (_qualified(schema, table),),
    ).fetchall():
        names.extend(attributes)
    return names


def _parents_first(rows: list[tuple], columns: list[str], references: list[str]) -> list[tuple]:
    """``rows`` ordered so a row follows every row its self-referencing columns name (by ``id``)."""

    if "id" not in columns:
        return rows
    key = columns.index("id")
    pointers = [columns.index(name) for name in references if name in columns]
    by_id = {row[key]: row for row in rows}
    ordered: list[tuple] = []
    seen: set = set()
    for row in rows:
        # Depth first, parents before the row; ``seen`` is set on entry so a cycle ends.
        stack = [(row, False)]
        while stack:
            current, expanded = stack.pop()
            if expanded:
                ordered.append(current)
                continue
            if current[key] in seen:
                continue
            seen.add(current[key])
            stack.append((current, True))
            for i in pointers:
                parent = by_id.get(current[i]) if current[i] is not None else None
                if parent is not None and parent[key] not in seen:
                    stack.append((parent, False))
    return ordered
