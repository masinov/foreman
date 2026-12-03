"""What differs between SQLite and Postgres, in one place.

While the store runs on both engines (``docs/guide/moving-the-store-to-postgres.md``)
a store module never asks which one it has: what differs is a fragment or a
statement here, chosen by the connection seam in ``base``. At the cutover the
SQLite half of this module is deleted, with the seam's placeholder translation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

from .migrations import MIGRATIONS, PYTHON_MIGRATIONS
from .postgres_migrations import POSTGRES_MIGRATIONS

_POSTGRES_SCHEMES = ("postgresql://", "postgres://")

#: Held by the one process that migrates a Postgres database ("Foreman").
MIGRATION_ADVISORY_LOCK = 0x466F72656D616E


def is_database_address(text: object) -> bool:
    """Whether ``text`` is a Postgres address (``postgresql://...``), not a SQLite path."""

    return isinstance(text, str) and text.strip().lower().startswith(_POSTGRES_SCHEMES)


def database_location(text: str) -> "Path | str":
    """What ``text`` names for a store to open: an address as it is, a path resolved.

    The one place outside the seam's own code that reads an address: a caller
    resolving ``--db`` or an environment variable hands the text here and
    passes on what comes back, without asking which engine it is.
    """

    if is_database_address(text):
        return text.strip()
    return Path(text).expanduser().resolve()


@dataclass(frozen=True)
class Dialect:
    """The statements and fragments of one engine."""

    name: str
    #: Opens a write transaction.
    begin_write: str
    #: The ledger of applied migrations, created before the first one.
    ledger_ddl: str
    #: The tables of the database, as rows with a ``name`` column.
    list_tables: str
    #: Migrations by version, and the ones that are code.
    migrations: Sequence[tuple[int, str, str]]
    python_migrations: dict[int, Callable]
    #: ``json_text("payload_json", "sha")``: a JSON object's key as text.
    json_text: Callable[[str, str], str]
    #: ``json_is_valid("payload_json")``: a condition, true when the column holds JSON.
    json_is_valid: Callable[[str], str]
    #: ``seconds_between("completed_at", "started_at")``: later minus earlier, in seconds.
    seconds_between: Callable[[str, str], str]
    #: ``group_concat("name", ", ")``: the values of a group joined.
    group_concat: Callable[[str, str], str]
    #: ``as_instant("a.at")``: a time column or expression as a value that orders by instant.
    as_instant: Callable[[str], str]
    #: The database's clock, as a value comparable with the time columns.
    clock_now: str
    #: ``clock_offset("CAST(? AS DOUBLE PRECISION)")``: the clock that many seconds from now.
    clock_offset: Callable[[str], str]
    #: Appended to a read that must keep its rows from changing until the transaction ends.
    lock_share: str


def _sqlite_json_text(column: str, key: str) -> str:
    return f"json_extract({column}, '$.{key}')"


def _postgres_json_text(column: str, key: str) -> str:
    return f"({column}::jsonb ->> '{key}')"


def _sqlite_seconds_between(later: str, earlier: str) -> str:
    return f"((julianday({later}) - julianday({earlier})) * 86400.0)"


def _postgres_seconds_between(later: str, earlier: str) -> str:
    return f"extract(epoch FROM ({later}::timestamptz - {earlier}::timestamptz))"


def sqlite_clock(offset_seconds: float = 0.0) -> str:
    """The clock a SQLite store has, as the text its time columns hold: microseconds, ``Z``.

    SQLite's own ``'now'`` has milliseconds only. The database is a file the
    process opens, so its clock is the process's own: ``foreman_clock`` is
    registered on each connection (``base``) and is the SQL end of this.
    """

    return (
        (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds))
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _sqlite_clock_offset(seconds: str) -> str:
    return f"foreman_clock({seconds})"


def _postgres_clock_offset(seconds: str) -> str:
    return f"(clock_timestamp() + ({seconds}) * interval '1 second')"


def _quoted(separator: str) -> str:
    return "'" + separator.replace("'", "''") + "'"


SQLITE = Dialect(
    name="sqlite",
    begin_write="BEGIN IMMEDIATE",
    ledger_ddl="""
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);
""",
    list_tables=(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ),
    migrations=MIGRATIONS,
    python_migrations=PYTHON_MIGRATIONS,
    json_text=_sqlite_json_text,
    json_is_valid=lambda column: f"json_valid({column})",
    seconds_between=_sqlite_seconds_between,
    group_concat=lambda expression, separator: f"group_concat({expression}, {_quoted(separator)})",
    as_instant=lambda expression: f"julianday({expression})",
    clock_now="foreman_clock()",
    clock_offset=_sqlite_clock_offset,
    lock_share="",
)

POSTGRES = Dialect(
    name="postgresql",
    begin_write="BEGIN",
    ledger_ddl="""
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL
);
""",
    list_tables=(
        "SELECT table_name AS name FROM information_schema.tables "
        "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
    ),
    migrations=POSTGRES_MIGRATIONS,
    python_migrations={},
    json_text=_postgres_json_text,
    # A jsonb column holds nothing else.
    json_is_valid=lambda column: "TRUE",
    seconds_between=_postgres_seconds_between,
    group_concat=lambda expression, separator: f"string_agg(({expression})::text, {_quoted(separator)})",
    as_instant=lambda expression: f"({expression})::timestamptz",
    # Not now(): that is the time the transaction began.
    clock_now="clock_timestamp()",
    clock_offset=_postgres_clock_offset,
    lock_share="FOR SHARE",
)
