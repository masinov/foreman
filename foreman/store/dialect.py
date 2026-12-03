"""What differs between SQLite and Postgres, in one place.

While the store runs on both engines (``docs/guide/moving-the-store-to-postgres.md``)
a store module never asks which one it has: what differs is a fragment or a
statement here, chosen by the connection seam in ``base``. At the cutover the
SQLite half of this module is deleted, with the seam's placeholder translation.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Sequence
from urllib.parse import quote, unquote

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


#: An address anywhere in a text, up to the first space (a quote may be in a password).
_ADDRESS_IN_TEXT = re.compile(r"(?i)\bpostgres(?:ql)?://[^\s<>]+")
#: What may follow an address in a text without being part of it.
_AFTER_ADDRESS = "\"'),.;:]}"
HIDDEN = "***"
#: The options of an address that hold a secret (libpq's own names).
_SECRET_OPTIONS = ("password", "sslpassword")
#: The options a handed-out address never carries: they say who logs in, or to what.
_LOGIN_OPTIONS = ("user", "password", "sslpassword", "dbname", "passfile", "service")


def _libpq_options(address: str) -> dict[str, str] | None:
    """The options of ``address`` as libpq reads them (decoded keys, values and userinfo).

    ``None`` when libpq cannot read it. libpq's own rules decide what is the
    password (``?password=`` beats the userinfo, ``?%70assword=`` is the same
    key, a ``@`` in a value is not a login), not a split by hand.
    """

    from psycopg.conninfo import conninfo_to_dict

    try:
        return {key: str(value) for key, value in conninfo_to_dict(address.strip()).items()}
    except Exception:  # noqa: BLE001 - a malformed address is hidden whole by the callers
        return None


def _read_oddly(options: dict[str, str]) -> bool:
    """Whether libpq read a ``@`` into where a server's name, port or database go.

    That is a password with an unencoded ``#``, ``/``, ``?`` or ``@`` that
    ended the login early: libpq reads it, wrongly, as host, port or database.
    """

    return any("@" in options.get(name, "") for name in ("host", "port", "dbname"))


def _legacy_password(address: str) -> str:
    """The password as a hand split reads it: all up to the last ``@`` is the login."""

    _scheme, separator, rest = address.partition("://")
    at = rest.rfind("@")
    if not separator or at < 0:
        return ""
    return rest[:at].partition(":")[2]


def _query_secrets(address: str) -> list[str]:
    """The values of ``password`` and ``sslpassword`` in the query, keys decoded as libpq decodes them."""

    _head, mark, query = address.partition("?")
    if not mark:
        return []
    found = []
    for pair in query.split("&"):
        key, equals, value = pair.partition("=")
        if equals and unquote(key).lower() in _SECRET_OPTIONS:
            found.append(value)
    return found


def address_secrets(address: str) -> list[str]:
    """The passwords an address holds, as written and decoded, for hiding from a message."""

    address = address.strip()
    options = _libpq_options(address)
    found = [options[name] for name in _SECRET_OPTIONS if options and options.get(name)]
    found += _query_secrets(address)
    found += [unquote(value) for value in found]
    if options is None or _read_oddly(options):
        # libpq cannot read it, or read a login as a host: the password is
        # then taken as a hand split takes it, all up to the last ``@``.
        legacy = _legacy_password(address)
        if legacy:
            found += [legacy, unquote(legacy)]
            # Each piece of a password that holds an ``@``: libpq may read the
            # first ``@`` as the end of the login and the rest as the host.
            found += [piece for piece in legacy.split("@") if piece]
    # Written in the address as it is, encoded.
    found += [quote(value, safe="") for value in list(found)]
    return sorted({value for value in found if value}, key=len, reverse=True)


def _authority(host: str, port: str) -> tuple[str, list[tuple[str, str]]]:
    """The ``host:port`` part of an address, and the options for what it cannot hold."""

    hosts = [h for h in host.split(",") if h]
    ports = [p for p in port.split(",") if p]
    if hosts and not any(h.startswith("/") for h in hosts):
        names = [f"[{h}]" if ":" in h else h for h in hosts]
        if len(ports) == len(hosts):
            names = [f"{n}:{p}" for n, p in zip(names, ports)]
        elif ports:
            return ",".join(names), [("port", port)]
        return ",".join(names), []
    extra = [("host", host)] if host else []
    return "", extra + ([("port", port)] if port else [])


def _address_from_options(scheme: str, options: dict[str, str]) -> str:
    """A ``postgresql://`` address written from options, as given."""

    options = dict(options)
    user = options.pop("user", None)
    password = options.pop("password", None)
    dbname = options.pop("dbname", None)
    authority, extra = _authority(options.pop("host", ""), options.pop("port", ""))
    extra += [(key, HIDDEN if key in _SECRET_OPTIONS else value) for key, value in options.items()]
    login = ""
    if user is not None or password is not None:
        login = quote(user or "", safe="")
        if password is not None:
            login += f":{HIDDEN}"
        login += "@"
    text = f"{scheme}://{login}{authority}"
    if dbname:
        text += "/" + quote(dbname, safe="")
    if extra:
        text += "?" + "&".join(f"{quote(k, safe='')}={quote(v, safe='*/:,')}" for k, v in extra)
    return text


def redacted_address(address: str) -> str:
    """The address with every password hidden, however it is spelled.

    Read by libpq's rules (``?password=`` after an ``@``, an encoded key,
    ``sslpassword``). What libpq cannot read is hidden whole, never shown.
    """

    address = address.strip()
    scheme, separator, _rest = address.partition("://")
    if not separator:
        return address
    options = _libpq_options(address)
    if options is None:
        return f"{scheme}://{HIDDEN}"
    shown = _address_from_options(scheme, options)
    # A secret the hand reading finds and libpq does not (an unencoded ``#``
    # or ``/`` in a password): over-hidden rather than shown.
    if _read_oddly(options):
        for secret in address_secrets(address):
            if secret != HIDDEN:
                shown = shown.replace(secret, HIDDEN)
    return shown


def handed_out_address(address: str, user: str, password: str, *, database: str | None = None) -> str:
    """``address`` with its own login and database replaced, its other options kept.

    Built from the parsed options: the user, password, passfile, service and
    (when ``database`` is given) database of the live address are dropped, so
    none of them overrides the login handed out.
    """

    options = _libpq_options(address)
    if options is None:
        raise ValueError("the database address cannot be read")
    kept = {k: v for k, v in options.items() if k not in _LOGIN_OPTIONS}
    authority, query = _authority(kept.pop("host", ""), kept.pop("port", ""))
    scheme = address.strip().partition("://")[0]
    query += list(kept.items())
    name = database if database is not None else options.get("dbname")
    text = f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}@{authority}"
    if name:
        text += "/" + quote(name, safe="")
    if query:
        text += "?" + "&".join(f"{quote(k, safe='')}={quote(v, safe='/:,')}" for k, v in query)
    return text


def address_for_database(address: str, database: str) -> str:
    """``address`` as it is, naming ``database`` instead of its own (for a login that sweeps every database)."""

    options = _libpq_options(address)
    if options is None:
        raise ValueError("the database address cannot be read")
    options["dbname"] = database
    scheme = address.strip().partition("://")[0]
    authority, query = _authority(options.pop("host", ""), options.pop("port", ""))
    user, password, name = options.pop("user", None), options.pop("password", None), options.pop("dbname")
    query += list(options.items())
    login = ""
    if user is not None or password is not None:
        login = quote(user or "", safe="")
        if password is not None:
            login += ":" + quote(password, safe="")
        login += "@"
    text = f"{scheme}://{login}{authority}/{quote(name, safe='')}"
    if query:
        text += "?" + "&".join(f"{quote(k, safe='')}={quote(v, safe='/:,')}" for k, v in query)
    return text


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


def _redact_match(match: "re.Match[str]") -> str:
    found = match.group(0)
    core = found.rstrip(_AFTER_ADDRESS)
    return redacted_address(core) + found[len(core) :]


def redact_text(text: str) -> str:
    """``text`` with every ``postgresql://`` address in it redacted."""

    return _ADDRESS_IN_TEXT.sub(_redact_match, text)


def database_display(text: str) -> str:
    """Where a database is, to show a person: a SQLite file's absolute path, or an address redacted."""

    if is_database_address(text):
        return redacted_address(text)
    return os.path.abspath(text)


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
