"""Moving an install's SQLite database to Postgres (``foreman db migrate-to-postgres``).

The cutover of ADR-0047 §2. With every engine stopped, the move:

1. refuses a source that an engine still holds (a live engine lease) or that is
   not at the last schema version SQLite had (``SQLITE_SCHEMA_VERSION``; an older
   file is migrated by the last Foreman that ran on SQLite), and a target that
   already holds tables;
2. builds the target's schema with Foreman's own migrations;
3. copies every table, parents before children, in one transaction, converting
   what the two engines store differently: SQLite's ``0``/``1`` become booleans;
   times (ISO 8601 text in UTC) become ``timestamptz``; JSON text goes into
   ``json``; text a Postgres cannot hold (a NUL) is replaced as every write
   replaces it (``clean_parameter``). The trigger that records a merge from its
   event is off while ``events`` is copied, because the rows it would make are
   copied themselves;
4. compares each table's row count before it commits.

The SQLite file is only read, with ``sqlite3``: no store opens it. This module
is the one place Foreman still reads SQLite.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .review_copy import _parents_first, _self_references, _tables_in_dependency_order

_LEDGER = "schema_migrations"

#: The schema version of the last SQLite store: Postgres's baseline builds that schema,
#: under the same number, and only a file at it has a place for every column.
SQLITE_SCHEMA_VERSION = 48

#: The last Foreman whose store ran on SQLite: it migrates an older file to ``SQLITE_SCHEMA_VERSION``.
LAST_SQLITE_FOREMAN = "commit bef1cb91, the merge of FOR-172"
_BATCH = 500


class MoveRefused(RuntimeError):
    """The move cannot start: what to do first is in the message."""


@dataclass
class MoveReport:
    #: Rows copied per table, in the order they were copied.
    rows: dict[str, int] = field(default_factory=dict)
    schema_version: int = 0

    @property
    def total(self) -> int:
        return sum(self.rows.values())


def check_source(source_path: Path) -> int:
    """The SQLite store's schema version, after refusing one that cannot be moved now."""

    if not source_path.is_file():
        raise MoveRefused(f"There is no SQLite database at {source_path}.")
    source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    try:
        try:
            version = source.execute(f"SELECT max(version) FROM {_LEDGER}").fetchone()[0] or 0
        except sqlite3.DatabaseError as exc:
            raise MoveRefused(f"{source_path} is not a Foreman SQLite database: {exc}.") from exc
        if version != SQLITE_SCHEMA_VERSION:
            raise MoveRefused(
                f"The SQLite database is at schema version {version}, and the move reads version "
                f"{SQLITE_SCHEMA_VERSION}, the last one SQLite had. "
                + (
                    f"Migrate it first with the last Foreman that ran on SQLite ({LAST_SQLITE_FOREMAN}): "
                    "its `foreman db migrate`."
                    if version < SQLITE_SCHEMA_VERSION
                    else "It was written by a Foreman this one does not know."
                )
            )
        # Times are ISO 8601 text in UTC, which compares as text.
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        held = source.execute(
            "SELECT project_id, holder_id, expires_at FROM leases "
            "WHERE resource_type = 'engine' AND status = 'active' AND expires_at >= ? "
            "ORDER BY project_id LIMIT 1",
            (now,),
        ).fetchone()
        if held is not None:
            project_id, holder, expires_at = held
            raise MoveRefused(
                f"An engine holds the project {project_id!r} (holder {holder}, until "
                f"{expires_at}): stop it (`foreman engine shutdown {project_id}`) and the "
                "dashboard, then move."
            )
    finally:
        source.close()
    return version


def move(source_path: Path, target_address: str) -> MoveReport:
    """Copy the SQLite store at ``source_path`` into the empty Postgres database at ``target_address``."""

    from . import ForemanStore
    from .postgres import PostgresConnection

    version = check_source(source_path)
    target = PostgresConnection(target_address)
    try:
        existing = target.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
        ).fetchone()[0]
        target.rollback()
    finally:
        target.close()
    if existing:
        raise MoveRefused(
            "The Postgres database already holds tables: the move goes only into an empty database, "
            "so nothing in it is overwritten or mixed."
        )
    try:
        with ForemanStore(target_address) as fresh:
            fresh.initialize()
            # Postgres has moved on from the last schema SQLite had: the
            # tables added since stay empty, and the version is Postgres's.
            version = fresh.schema_version()
        return _copy_all(source_path, target_address, version)
    except BaseException:
        # It was empty: it is left empty, so the move can be run again.
        _empty_again(target_address)
        raise


def _empty_again(target_address: str) -> None:
    from .postgres import PostgresConnection

    target = PostgresConnection(target_address)
    try:
        for (table,) in target.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
        ).fetchall():
            target.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
        target.commit()
    finally:
        target.close()


def _copy_all(source_path: Path, target_address: str, version: int) -> MoveReport:
    from .postgres import PostgresConnection

    source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    source.row_factory = None
    target = PostgresConnection(target_address)
    report = MoveReport(schema_version=version)
    try:
        tables = [name for name in _tables_in_dependency_order(target) if name != _LEDGER]
        source_tables = {
            row[0]
            for row in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        missing = sorted(source_tables - set(tables) - {_LEDGER, "sqlite_sequence"})
        if missing:
            raise MoveRefused(f"Tables of the SQLite database have no place in Postgres: {', '.join(missing)}.")
        triggers = target.execute(
            "SELECT DISTINCT tgrelid::regclass::text FROM pg_trigger WHERE NOT tgisinternal"
        ).fetchall()
        with_triggers = [row[0].strip('"') for row in triggers]
        for table in with_triggers:
            target.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER USER')
        for table in tables:
            report.rows[table] = _copy_table(source, target, table) if table in source_tables else 0
        for table in with_triggers:
            target.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER USER')
        for table, copied in report.rows.items():
            counted = target.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            if counted != copied:
                raise RuntimeError(f"{table}: {copied} rows were read and {counted} are in Postgres")
        target.commit()
    except BaseException:
        target.rollback()
        raise
    finally:
        target.close()
        source.close()
    return report


def _column_types(target, table: str) -> dict[str, str]:
    return {
        name: kind
        for name, kind in target.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    }


def _copy_table(source: sqlite3.Connection, target, table: str) -> int:
    types = _column_types(target, table)
    present = [row[1] for row in source.execute(f'PRAGMA table_info("{table}")').fetchall()]
    unknown = sorted(set(present) - set(types))
    if unknown:
        raise MoveRefused(
            f"The table {table} has other columns in SQLite ({', '.join(unknown)} "
            "differ): the two schemas are not the same version."
        )
    # A column Postgres has gained since SQLite's last schema keeps its
    # default: SQLite has nothing to put in it.
    columns = [name for name in types if name in set(present)]
    booleans = [i for i, name in enumerate(columns) if types[name] == "boolean"]
    listed = ", ".join(f'"{name}"' for name in columns)
    insert = f'INSERT INTO "{table}" ({listed}) VALUES ({", ".join("%s" for _ in columns)})'
    cursor = source.execute(f'SELECT {listed} FROM "{table}"')

    def converted(row: tuple) -> tuple:
        if not booleans:
            return row
        values = list(row)
        for i in booleans:
            values[i] = _boolean(values[i], table, columns[i])
        return tuple(values)

    own = _self_references(target, table)
    copied = 0
    if own:
        rows = _parents_first([converted(tuple(row)) for row in cursor.fetchall()], columns, own)
        for start in range(0, len(rows), _BATCH):
            target.executemany(insert, rows[start : start + _BATCH])
        return len(rows)
    while True:
        batch = cursor.fetchmany(_BATCH)
        if not batch:
            return copied
        target.executemany(insert, [converted(tuple(row)) for row in batch])
        copied += len(batch)


def _boolean(value, table: str, column: str):
    if value is None or isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.lower() in ("true", "false", "0", "1"):
        return value.lower() in ("true", "1")
    raise MoveRefused(f"{table}.{column} holds {value!r}, which is not a boolean.")
