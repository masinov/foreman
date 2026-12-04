"""Moving an install's SQLite database to Postgres (``foreman db migrate-to-postgres``).

The cutover of ADR-0047 §2. With every engine stopped, the move:

1. refuses a source that an engine still holds (a live engine lease) or that is
   not at the code's schema version (``foreman db migrate`` first), and a target
   that already holds tables;
2. builds the target's schema with Foreman's own migrations;
3. copies every table, parents before children, in one transaction, converting
   what the two engines store differently: SQLite's ``0``/``1`` become booleans;
   times (ISO 8601 text in UTC) become ``timestamptz``; JSON text goes into
   ``json``; text a Postgres cannot hold (a NUL) is replaced as every write
   replaces it (``clean_parameter``). The trigger that records a merge from its
   event is off while ``events`` is copied, because the rows it would make are
   copied themselves;
4. compares each table's row count before it commits.

The SQLite file is only read.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .review_copy import _parents_first, _self_references, _tables_in_dependency_order

_LEDGER = "schema_migrations"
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

    from . import ForemanStore

    if not source_path.is_file():
        raise MoveRefused(f"There is no SQLite database at {source_path}.")
    with ForemanStore(source_path) as store:
        version, latest = store.schema_version(), store.latest_schema_version()
        if version != latest:
            raise MoveRefused(
                f"The SQLite database is at schema version {version} and this Foreman's is {latest}: "
                "run `foreman db migrate` first, so both are the same."
            )
        now = datetime.now(timezone.utc)
        for project in store.list_projects():
            lock = store.get_engine_lock(project.id)
            if lock is not None and not lock.is_expired(now):
                raise MoveRefused(
                    f"An engine holds the project {project.id!r} (holder {lock.holder_id}, until "
                    f"{lock.expires_at}): stop it (`foreman engine shutdown {project.id}`) and the "
                    "dashboard, then move."
                )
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
            "WHERE table_schema = current_schema() AND table_name = ? ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    }


def _copy_table(source: sqlite3.Connection, target, table: str) -> int:
    types = _column_types(target, table)
    present = [row[1] for row in source.execute(f'PRAGMA table_info("{table}")').fetchall()]
    if set(present) != set(types):
        raise MoveRefused(
            f"The table {table} has other columns in SQLite ({', '.join(sorted(set(present) ^ set(types)))} "
            "differ): the two schemas are not the same version."
        )
    columns = list(types)
    booleans = [i for i, name in enumerate(columns) if types[name] == "boolean"]
    listed = ", ".join(f'"{name}"' for name in columns)
    insert = f'INSERT INTO "{table}" ({listed}) VALUES ({", ".join("?" for _ in columns)})'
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
