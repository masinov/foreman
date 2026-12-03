"""What differs between SQLite and Postgres, in one place.

While the store runs on both engines (``docs/guide/moving-the-store-to-postgres.md``)
a store module never asks which one it has: what differs is a fragment or a
statement here, chosen by the connection seam in ``base``. At the cutover the
SQLite half of this module is deleted, with the seam's placeholder translation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Sequence
from urllib.parse import unquote

from .migrations import MIGRATIONS, PYTHON_MIGRATIONS
from .postgres_migrations import POSTGRES_MIGRATIONS

_POSTGRES_SCHEMES = ("postgresql://", "postgres://")

#: Held by the one process that migrates a Postgres database ("Foreman").
MIGRATION_ADVISORY_LOCK = 0x466F72656D616E
#: The lock every Postgres write transaction takes first and holds to its end, so
#: writers take turns as they do under SQLite's ``BEGIN IMMEDIATE``.
WRITER_ADVISORY_LOCK = 0x466F72656D616F


def is_database_address(text: object) -> bool:
    """Whether ``text`` is a Postgres address (``postgresql://...``), not a SQLite path."""

    return isinstance(text, str) and text.strip().lower().startswith(_POSTGRES_SCHEMES)


#: The password given as a parameter of the address: ``?password=...``.
_QUERY_PASSWORD = re.compile(r"(?i)([?&]password=)[^&]*")
#: An address anywhere in a text, up to the first space or quote.
_ADDRESS_IN_TEXT = re.compile(r"(?i)\bpostgres(?:ql)?://[^\s\"'<>]+")
HIDDEN = "***"


def _split_address(address: str) -> tuple[str, str | None, str] | None:
    """(scheme, userinfo or None, rest) of an address, read by hand.

    ``urlsplit`` cannot be trusted with a password that holds an unencoded
    ``#``, ``/`` or ``?``: it ends the authority there and the rest of the
    password lands in the path or the query. The userinfo is therefore
    everything up to the last ``@`` of the address: a secret is over-hidden
    rather than shown.
    """

    scheme, separator, rest = address.partition("://")
    if not separator:
        return None
    at = rest.rfind("@")
    if at < 0:
        return scheme, None, rest
    return scheme, rest[:at], rest[at + 1 :]


def redacted_address(address: str) -> str:
    """The address with every password hidden: in its userinfo and in ``?password=``."""

    address = address.strip()
    parts = _split_address(address)
    if parts is None:
        return address
    scheme, userinfo, rest = parts
    rest = _QUERY_PASSWORD.sub(lambda m: m.group(1) + HIDDEN, rest)
    if userinfo is None:
        return f"{scheme}://{rest}"
    user, colon, _password = userinfo.partition(":")
    shown = f"{user}:{HIDDEN}" if colon else user
    return f"{scheme}://{shown}@{rest}"


def address_secrets(address: str) -> list[str]:
    """The passwords an address holds, as written and decoded, for hiding from a message."""

    parts = _split_address(address.strip())
    if parts is None:
        return []
    _scheme, userinfo, rest = parts
    password = (userinfo or "").partition(":")[2]
    found = [password] if password else []
    found += [m.group(0).split("=", 1)[1] for m in _QUERY_PASSWORD.finditer(rest)]
    found += [unquote(value) for value in found]
    # libpq ends the userinfo at the first ``@``, so a password holding one has
    # its tail read as the host, and an error quotes that tail ("failed to
    # resolve host 'tail@127.0.0.1'").
    for value in list(found):
        position = value.find("@")
        while position >= 0:
            found.append(value[position + 1 :])
            position = value.find("@", position + 1)
    return sorted({value for value in found if value}, key=len, reverse=True)


def scrub_secrets(text: str, addresses: Iterable[str | None]) -> str:
    """``text`` with the passwords of ``addresses`` hidden, and any address in it redacted.

    A driver's error may quote what it was given (``invalid percent-encoded
    token: ...``); nothing it says is shown before this has seen it.
    """

    for address in addresses:
        if address:
            for secret in address_secrets(address):
                text = text.replace(secret, HIDDEN)
    return redact_text(text)


def redact_text(text: str) -> str:
    """``text`` with every ``postgresql://`` address in it redacted."""

    return _ADDRESS_IN_TEXT.sub(lambda m: redacted_address(m.group(0)), text)


def database_location(text: str) -> "Path | str":
    """What ``text`` names for a store to open: an address as it is, a path resolved.

    The one place outside the seam's own code that reads an address: a caller
    resolving ``--db`` or an environment variable hands the text here and
    passes on what comes back, without asking which engine it is.
    """

    if is_database_address(text):
        return text.strip()
    return Path(text).expanduser().resolve()


def database_handoff(location: str, environment_name: str) -> tuple[str | None, dict[str, str]]:
    """How to give the database ``location`` to a process this one starts.

    ``(argument, environment)``: a file's path goes as an argument; an address
    holds the server's password, which an argument would show in ``ps``, so it
    goes in the environment under ``environment_name`` and the argument is
    ``None``.
    """

    if is_database_address(location):
        return None, {environment_name: location.strip()}
    return location, {}


def database_folder(location: str) -> Path | None:
    """The folder a database file is in, or ``None`` for a database that is not a file."""

    if is_database_address(location):
        return None
    return Path(location).parent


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
    #: ``json_path_text("operations_json", 0, "kind")``: the text at a path of keys and indexes.
    json_path_text: Callable[..., str]
    #: ``json_values("?")``: a subquery with one column, ``value``, holding the text of each
    #: element of a JSON array given as one parameter.
    json_values: Callable[[str], str]
    #: ``json_pairs("?")``: a subquery with columns ``first`` and ``second``, the two
    #: elements of each pair in a JSON array of two-element arrays given as one parameter.
    json_pairs: Callable[[str], str]
    #: ``like_nocase("title", "?")``: a condition, the column matching a pattern whose
    #: ``\`` escapes, without regard to case (SQLite's ``LIKE`` ignores case, Postgres's not).
    like_nocase: Callable[[str, str], str]
    #: ``json_object("'tag'", "x.tag", "'sha'", "x.sha")``: a JSON object from key and value expressions.
    json_object: Callable[..., str]
    #: ``as_text("tool_uses_json")``: a column as text, to be matched by ``LIKE``.
    as_text: Callable[[str], str]


def _sqlite_scalar_text(column: str, path: str) -> str:
    """``json_extract`` as text whatever the value: a number as written, a flag as ``true``/``false``.

    Bare, SQLite gives a number and ``1`` for true; Postgres's ``->>`` gives
    text. A caller reads text on both.
    """

    return (
        f"(CASE json_type({column}, '{path}') WHEN 'true' THEN 'true' WHEN 'false' THEN 'false' "
        f"ELSE CAST(json_extract({column}, '{path}') AS TEXT) END)"
    )


def _sqlite_json_text(column: str, key: str) -> str:
    return _sqlite_scalar_text(column, f"$.{key}")


def _postgres_json_text(column: str, key: str) -> str:
    return f"({column}::json ->> '{key}')"


def _sqlite_json_path_text(column: str, *path: "str | int") -> str:
    steps = "".join(f"[{step}]" if isinstance(step, int) else f".{step}" for step in path)
    return _sqlite_scalar_text(column, f"${steps}")


def _postgres_json_path_text(column: str, *path: "str | int") -> str:
    return f"({column}::json #>> '{{{','.join(str(step) for step in path)}}}')"


def _sqlite_json_values(parameter: str) -> str:
    return f"(SELECT value FROM json_each({parameter}))"


def _postgres_json_values(parameter: str) -> str:
    return f"(SELECT value FROM json_array_elements_text(({parameter})::json) AS element(value))"


def _sqlite_json_pairs(parameter: str) -> str:
    return (
        "(SELECT json_extract(value, '$[0]') AS first, json_extract(value, '$[1]') AS second "
        f"FROM json_each({parameter}))"
    )


def _postgres_json_pairs(parameter: str) -> str:
    return (
        "(SELECT pair ->> 0 AS first, pair ->> 1 AS second "
        f"FROM json_array_elements(({parameter})::json) AS element(pair))"
    )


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
    json_path_text=_sqlite_json_path_text,
    json_values=_sqlite_json_values,
    json_pairs=_sqlite_json_pairs,
    like_nocase=lambda column, pattern: f"{column} LIKE {pattern} ESCAPE '\\'",
    json_object=lambda *pairs: f"json_object({', '.join(pairs)})",
    as_text=lambda column: column,
)

POSTGRES = Dialect(
    name="postgresql",
    begin_write=f"BEGIN; SELECT pg_advisory_xact_lock({WRITER_ADVISORY_LOCK})",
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
    # A json column holds nothing else.
    json_is_valid=lambda column: "TRUE",
    seconds_between=_postgres_seconds_between,
    group_concat=lambda expression, separator: f"string_agg(({expression})::text, {_quoted(separator)})",
    as_instant=lambda expression: f"({expression})::timestamptz",
    # Not now(): that is the time the transaction began.
    clock_now="clock_timestamp()",
    clock_offset=_postgres_clock_offset,
    lock_share="FOR SHARE",
    json_path_text=_postgres_json_path_text,
    json_values=_postgres_json_values,
    json_pairs=_postgres_json_pairs,
    like_nocase=lambda column, pattern: f"{column} ILIKE {pattern} ESCAPE '\\'",
    json_object=lambda *pairs: f"json_build_object({', '.join(pairs)})",
    as_text=lambda column: f"({column})::text",
)
