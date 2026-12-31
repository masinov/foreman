"""A review's own copy of the database: this project's rows, and no credentials.

A review's sandbox cannot reach the live database, and its screenshot script
serves the dashboard from one. ``make_review_copy`` gives it a database of its
own: a database and a role made for this review in a Postgres container of
Foreman's own (``postgres_container.py``, the owner's decision of 2026-12-03),
never on the server the live database is on or any server named in the
configuration. The copy holds the same rows and nothing else; ``live.url``
holds its address, which names a unix socket (the sandbox has no network) and
is built here alone: no option of the live address reaches it. The role owns
that database and can reach nothing else in the container. ``drop`` removes the
role and database, and the container when the copy made it.

Another project's rows are taken out, and so is every table that
holds a credential, a destination, a conversation or a lease
(``TABLES_EMPTIED_IN_A_COPY``). What names a row of such a table goes too: the
column is emptied (``COLUMNS_EMPTIED_IN_A_COPY``) or the row left out
(``ROWS_LEFT_OUT_OF_A_COPY``). Only ``foreman/store`` imports the drivers.

The projects keep their real repository paths, so a copy says that it is one
(``COPY_MARK_TABLE``, a table only a copy has): no engine or worker runs on it
(``StoreBase.refuse_on_a_copy``), and nothing a dashboard or a command does on it
reaches a repository (``domain/on_a_copy.py``).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .addresses import is_database_address
from .base import COPY_MARK_TABLE

logger = logging.getLogger(__name__)

#: Written beside a copy that could not be made, so the review is told and does not run silently without one.
COPY_FAILED_FILE = "copy-failed.txt"

#: Tables a review's copy never carries, whatever the project: credentials, people,
#: where notifications go and what they said, the manager's conversations
#: (which can hold anything the operator typed), engine leases.
TABLES_EMPTIED_IN_A_COPY: tuple[str, ...] = (
    "api_tokens",
    "people",
    "sessions",
    "password_links",
    "personal_tokens",
    "device_codes",
    "project_members",
    "workers",
    "worker_steps",
    "worker_step_events",
    "notification_destinations",
    "notification_deliveries",
    "meta_sessions",
    "meta_turns",
    "leases",
)

#: Columns that name a row of a table a copy does not carry: left empty.
COLUMNS_EMPTIED_IN_A_COPY: dict[str, tuple[str, ...]] = {
    "tasks": ("responsible_id",),
}

#: The same, where the row is nothing without the one it names: a row with a value there is left out.
ROWS_LEFT_OUT_OF_A_COPY: dict[str, tuple[str, ...]] = {
    # A worker's own resource (ADR-0051 decision 9); its place needs the worker.
    "resources": ("worker_id",),
}

#: Where a copy is written in the directory it is given (``.review/``).
POSTGRES_COPY_FILE = "live.url"

#: The migration ledger: the copy's own is made by migrating it, not copied.
_LEDGER = "schema_migrations"
_BATCH = 500


@dataclass
class ReviewCopy:
    """A copy that has been made: where it is, and how to remove it."""

    #: The ``postgresql://`` address of the copy.
    location: str
    #: The file the location was written to.
    file: Path
    #: The directory of the unix socket the copy is reached through; the sandbox must read it.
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
    behind when the copy fails. The copy is made in a container of its
    own from ``container_factory`` (``PostgresContainer.private`` by default),
    removed with the copy.
    """

    location = getattr(store, "location", "")
    if not is_database_address(location):
        return None
    directory.mkdir(parents=True, exist_ok=True)
    # A failure written for an earlier copy is not this one's.
    (directory / COPY_FAILED_FILE).unlink(missing_ok=True)
    return _postgres_copy(location, project_id, directory / POSTGRES_COPY_FILE, container_factory)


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
            # Before any row: a copy with a project in it is never without its mark.
            _mark_as_copy(target_connection)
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


def _mark_as_copy(target) -> None:
    """Make ``target`` say that it is a copy. Only an empty one: a database with a project in it is refused."""

    if target.execute("SELECT EXISTS (SELECT 1 FROM projects)").fetchone()[0]:
        raise RuntimeError("a database that already holds a project is not marked as a copy")
    target.execute(f"CREATE TABLE {COPY_MARK_TABLE} AS SELECT clock_timestamp() AS made_at")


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
        "WHERE c.oid = to_regclass(%s)",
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
            "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name",
            (schema,),
        ).fetchall()
    ]
    depends: dict[str, set[str]] = {name: set() for name in tables}
    for child, parent in source.execute(
        "SELECT c.conrelid::regclass::text, c.confrelid::regclass::text "
        "FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "WHERE c.contype = 'f' AND n.nspname = %s",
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
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
            (schema, table),
        ).fetchall()
    ]


def _copy_rows(source, target, project_id: str | None, schema: str = "public") -> None:
    for table in _tables_in_dependency_order(source, schema):
        # The mark is the copy's own, also when what is copied is itself a copy.
        if table in (_LEDGER, COPY_MARK_TABLE) or table in TABLES_EMPTIED_IN_A_COPY:
            continue
        wanted = _columns(source, table, schema)
        emptied = COLUMNS_EMPTIED_IN_A_COPY.get(table, ())
        columns = [
            name for name in _columns(target, table) if name in wanted and name not in emptied
        ]
        if not columns:
            continue
        where, params = _rows_wanted(table, columns, project_id, schema)
        listed = ", ".join(f'"{name}"' for name in columns)
        # A column the database numbers itself (a ledger's ``seq``) keeps the
        # source's numbers: the copy reads in the same order as the source.
        numbered = [name for name in _identity_columns(target, table) if name in columns]
        overriding = " OVERRIDING SYSTEM VALUE" if numbered else ""
        insert = (
            f'INSERT INTO "{table}" ({listed}){overriding} '
            f'VALUES ({", ".join("%s" for _ in columns)})'
        )
        cursor = source.execute(f'SELECT {listed} FROM {_qualified(schema, table)}{where}', params)
        own = _self_references(source, table, schema)
        if own:
            # A row may be stored before the row it points at: parents first.
            rows = _parents_first([tuple(row) for row in cursor.fetchall()], columns, own)
            for start in range(0, len(rows), _BATCH):
                target.executemany(insert, rows[start : start + _BATCH])
        else:
            while True:
                batch = cursor.fetchmany(_BATCH)
                if not batch:
                    break
                target.executemany(insert, [tuple(row) for row in batch])
        for name in numbered:
            _number_after_the_copied(target, table, name)
        if table == "resources" and project_id is not None:
            _forget_other_projects_makers(target, project_id)


def _forget_other_projects_makers(target, project_id: str) -> None:
    """A server's resource made by another project's task keeps that one did, and not which."""

    target.execute(
        "UPDATE resources SET made_by_task_id = '', made_by_task_key = '', made_by_project_id = '' "
        "WHERE made_by_project_id <> %s",
        (project_id,),
    )


def _rows_wanted(
    table: str, columns: list[str], project_id: str | None, schema: str
) -> tuple[str, tuple[str, ...]]:
    """The ``WHERE`` (or nothing) that picks the rows of ``table`` a copy carries, and its parameters."""

    conditions = [f'"{name}" IS NULL' for name in ROWS_LEFT_OUT_OF_A_COPY.get(table, ()) if name in columns]
    params: tuple[str, ...] = ()
    if project_id is not None:
        if table == "projects":
            conditions.append("id = %s")
            params = (project_id,)
        elif table == "resources":
            # The server's resources belong to no project; ``project_resources`` names the project's.
            named = _qualified(schema, "project_resources")
            conditions.append(
                f"(project_id = %s OR id IN (SELECT resource_id FROM {named} WHERE project_id = %s))"
            )
            params = (project_id, project_id)
        elif "project_id" in columns:
            conditions.append("project_id = %s")
            params = (project_id,)
    return (" WHERE " + " AND ".join(conditions) if conditions else ""), params


def _identity_columns(connection, table: str) -> list[str]:
    """The columns of ``table`` the database numbers itself (``GENERATED ... AS IDENTITY``)."""

    return [
        row[0]
        for row in connection.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s AND is_identity = 'YES' "
            "ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    ]


def _number_after_the_copied(connection, table: str, column: str) -> None:
    """The next number the copy gives is past every copied one, so a row written to it does not collide."""

    highest = connection.execute(f'SELECT MAX("{column}") FROM "{table}"').fetchone()[0]
    if highest is not None:
        connection.execute(
            "SELECT setval(pg_get_serial_sequence(%s, %s), %s)", (f'"{table}"', column, highest)
        )


def _self_references(source, table: str, schema: str = "public") -> list[str]:
    """The columns of ``table`` that point at its own rows (``findings.duplicate_of``)."""

    names: list[str] = []
    for (attributes,) in source.execute(
        "SELECT ARRAY(SELECT a.attname FROM unnest(c.conkey) k JOIN pg_attribute a "
        "ON a.attrelid = c.conrelid AND a.attnum = k) FROM pg_constraint c "
        "WHERE c.contype = 'f' AND c.conrelid = c.confrelid AND c.conrelid = %s::regclass",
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
