"""The Postgres end of the connection seam: psycopg 3 behind SQLite's connection API.

The store's modules write SQL with ``?`` placeholders and read rows by name or
position, as ``sqlite3`` gives them. ``PostgresConnection`` takes that calls
and runs them on psycopg: ``?`` becomes ``%s``, a row reads by name and by
position, and a write starts a transaction that ``commit()`` ends, as in
``sqlite3``'s default mode. The loaders hand times back as ISO 8601 text in UTC
and JSON as text, so rows read the same as SQLite's (``rows.py`` is unchanged).

Only ``foreman/store`` imports psycopg. This module goes at the cutover, when
the SQL is written for Postgres directly.
"""

from __future__ import annotations

import re
import time
from typing import Any, Iterable, Sequence

from ..domain.childenv import register_database_address
from .dialect import POSTGRES, redacted_address, scrub_secrets  # noqa: F401 - redacted_address is re-exported

#: The channel a committed write rings: a doorbell, not a log. A listener that
#: hears it reads the tables; one that was away reads them anyway (``changes.py``).
CHANGE_CHANNEL = "foreman_changes"

#: Statements that start a transaction when none is open, as in ``sqlite3``.
_WRITES = re.compile(r"\s*(?:INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


def translate_placeholders(sql: str) -> str:
    """``?`` to ``%s``, and a literal ``%`` to ``%%``, outside quotes and comments."""

    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        char = sql[i]
        if char in ("'", '"'):
            end = i + 1
            while end < n:
                if sql[end] == char:
                    if end + 1 < n and sql[end + 1] == char:
                        end += 2
                        continue
                    break
                end += 1
            out.append(sql[i : end + 1].replace("%", "%%"))
            i = end + 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end == -1 else end
            out.append(sql[i:end].replace("%", "%%"))
            i = end
        elif char == "?":
            out.append("%s")
            i += 1
        elif char == "%":
            out.append("%%")
            i += 1
        else:
            out.append(char)
            i += 1
    return "".join(out)


# SQLite holds any JSON text. Postgres's operators (``->>``, ``json_array_elements``)
# fail on what it cannot decode: ``\u0000`` and a lone surrogate (``"\ud83d"``,
# an emoji cut in two); and a text column holds no NUL character. An agent's
# output can carry any of them, and a step must not fail for that, so a JSON
# document or text about to be written has each replaced by U+FFFD, the
# replacement character.
_UNICODE_ESCAPE = re.compile(r"(?<!\\)((?:\\\\)*)\\u([0-9a-fA-F]{4})")


def _is_high(code: int) -> bool:
    return 0xD800 <= code <= 0xDBFF


def _is_low(code: int) -> bool:
    return 0xDC00 <= code <= 0xDFFF


def clean_json_escapes(text: str) -> str:
    """``text``, a JSON document, with escaped NULs and lone surrogates made U+FFFD."""

    matches = list(_UNICODE_ESCAPE.finditer(text))
    if not matches:
        return text
    codes = [int(match.group(2), 16) for match in matches]
    bad: set[int] = set()
    for index, (match, code) in enumerate(zip(matches, codes)):
        if code == 0:
            bad.add(index)
        elif _is_high(code):
            following = matches[index + 1] if index + 1 < len(matches) else None
            if not (
                following is not None
                and following.start() == match.end()
                and not following.group(1)
                and _is_low(codes[index + 1])
            ):
                bad.add(index)
        elif _is_low(code):
            previous = matches[index - 1] if index > 0 else None
            if not (
                previous is not None
                and previous.end() == match.start() + len(match.group(1))
                and not match.group(1)
                and _is_high(codes[index - 1])
            ):
                bad.add(index)
    if not bad:
        return text
    out: list[str] = []
    last = 0
    for index, match in enumerate(matches):
        if index in bad:
            out.append(text[last : match.start(2) - 2])
            out.append("\\ufffd")
            last = match.end()
    out.append(text[last:])
    return "".join(out)


def clean_parameter(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if "\x00" in value:
        value = value.replace("\x00", "\ufffd")
    if "\\u" in value and value.lstrip()[:1] in ("{", "["):
        value = clean_json_escapes(value)
    return value


class Row(tuple):
    """A result row that reads by column name and by position, as ``sqlite3.Row``."""

    _index: dict[str, int]

    def __new__(cls, values: Iterable[Any], index: dict[str, int]) -> "Row":
        row = super().__new__(cls, values)
        row._index = index
        return row

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return super().__getitem__(self._index[key])
        return super().__getitem__(key)

    def keys(self) -> list[str]:
        return list(self._index)


def _row_factory(cursor: Any):
    description = cursor.description
    index = {column.name: position for position, column in enumerate(description or ())}

    def make(values: Sequence[Any]) -> Row:
        return Row(values, index)

    return make


def _register_loaders(connection: Any) -> None:
    from psycopg.types.datetime import TimestamptzLoader
    from psycopg.types.string import TextLoader
    from datetime import timezone

    class IsoUtcTimestamptz(TimestamptzLoader):
        def load(self, data):  # type: ignore[override]
            moment = super().load(data).astimezone(timezone.utc)
            text = moment.isoformat(timespec="microseconds" if moment.microsecond else "seconds")
            return text.replace("+00:00", "Z")

    adapters = connection.adapters
    adapters.register_loader("timestamptz", IsoUtcTimestamptz)
    adapters.register_loader("jsonb", TextLoader)
    adapters.register_loader("json", TextLoader)


def connection_options(address: str, busy_timeout_seconds: float) -> str:
    """The ``options`` a connection starts with: the address's own, then ours.

    ``timezone=UTC`` is always ours (the loaders read UTC); ``lock_timeout`` is
    ours unless the address names one. Anything else in the address's
    ``options`` (``statement_timeout``, ``search_path``) is kept.
    """

    from psycopg.conninfo import conninfo_to_dict

    given = (conninfo_to_dict(address).get("options") or "").strip()
    ours = ["-c timezone=UTC"]
    if "lock_timeout" not in given:
        ours.append(f"-c lock_timeout={int(busy_timeout_seconds * 1000)}")
    return " ".join(part for part in (given, *ours) if part)


class PostgresConnection:
    """A pooled psycopg connection that answers the calls the store makes of ``sqlite3``.

    Connections come from psycopg's pool (ADR-0047 §2), checked when taken, so
    a backend that was killed or restarted is replaced on the next call and
    never fails it. A write transaction keeps one connection from its BEGIN
    to its COMMIT or ROLLBACK; every other statement borrows one for its own
    length (results are read into the cursor, so it is returned at once).
    """

    #: Connections one store may hold at once: its transaction's, and a borrowed one.
    POOL_SIZE = 4

    def __init__(self, address: str, busy_timeout_seconds: float = 30.0) -> None:
        import psycopg
        from psycopg_pool import ConnectionPool

        # Children of this process that are not Foreman never get it, under any name.
        register_database_address(address)
        try:
            self._pool = self._open_pool(ConnectionPool, address, busy_timeout_seconds)
        except Exception as exc:  # noqa: BLE001 - said without the password the driver may quote
            # A malformed address makes the driver quote it ("invalid
            # percent-encoded token: ..."), password included.
            message = scrub_secrets(str(exc), [address])
            raise psycopg.OperationalError(message) from None
        # The connection holding the open write transaction, if any.
        self._held: Any = None
        # Whether the open transaction wrote: only a write rings the doorbell.
        self._wrote = False
        # ``sqlite3``'s ``set_trace_callback``: told each statement as it runs.
        self._trace: Any = None

    def _open_pool(self, pool_class: Any, address: str, busy_timeout_seconds: float) -> Any:
        # Autocommit, with transactions begun and ended here: a read leaves
        # nothing open, and a write is a transaction until ``commit()``.
        pool = pool_class(
            address,
            min_size=1,
            max_size=self.POOL_SIZE,
            open=False,
            check=pool_class.check_connection,
            configure=_register_loaders,
            kwargs={
                "autocommit": True,
                "row_factory": _row_factory,
                "options": connection_options(address, busy_timeout_seconds),
            },
        )
        try:
            pool.open(wait=True, timeout=busy_timeout_seconds)
        except BaseException:
            pool.close()
            raise
        return pool

    def set_trace_callback(self, callback: Any) -> None:
        self._trace = callback

    @property
    def in_transaction(self) -> bool:
        return self._held is not None

    def _run(self, sql: str, params: Sequence[Any] | None = None):
        if self._held is not None:
            return self._held.execute(sql, params)
        with self._pool.connection() as raw:
            return raw.execute(sql, params)

    def _release(self) -> None:
        held, self._held = self._held, None
        self._wrote = False
        if held is not None:
            self._pool.putconn(held)

    def execute(self, sql: str, params: Sequence[Any] | None = None):
        if params is not None:
            sql = translate_placeholders(sql)
            params = tuple(clean_parameter(value) for value in params)
        if self._trace is not None:
            self._trace(sql)
        writes = _WRITES.match(sql) is not None
        if params is None and sql.lstrip()[:5].upper() == "BEGIN":
            return self._begin_write(sql)
        if writes and not self.in_transaction:
            self._begin_write(POSTGRES.begin_write)
        if writes:
            self._wrote = True
        return self._run(sql, params)

    def _begin_write(self, sql: str):
        """Begin a write transaction holding the writers' lock; a failed wait leaves none open."""

        if self._held is not None:
            return self._held.execute(sql)
        raw = self._pool.getconn()
        try:
            cursor = raw.execute(sql)
        except BaseException:
            try:
                if not raw.closed:
                    raw.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - a broken connection is dropped by the pool
                pass
            self._pool.putconn(raw)
            raise
        self._held = raw
        return cursor

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> None:
        for params in seq_of_params:
            self.execute(sql, params)

    def executescript(self, script: str) -> None:
        """Run a script of several statements (no placeholders), as one batch."""

        if self.in_transaction:
            self.commit()
        self._run(script)

    def commit(self) -> None:
        if self._held is not None:
            try:
                if self._wrote:
                    # Delivered when the transaction commits, and not if it rolls
                    # back; one notice however many writes the transaction made.
                    self._held.execute("SELECT pg_notify(%s, '')", (CHANGE_CHANNEL,))
                self._held.execute("COMMIT")
            finally:
                self._release()
        self._wrote = False

    def rollback(self) -> None:
        if self._held is not None:
            try:
                self._held.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - the backend is gone: its transaction went with it
                pass
            finally:
                self._release()
        self._wrote = False

    def close(self) -> None:
        self.rollback()
        self._pool.close()

    def __enter__(self) -> "PostgresConnection":
        return self

    def __exit__(self, exc_type: object, *_: object) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


    # ``row_factory`` is set on a sqlite3 connection; the rows here already read by name.
    @property
    def row_factory(self) -> None:
        return None

    @row_factory.setter
    def row_factory(self, _value: object) -> None:
        return None


class ChangeListener:
    """One direct connection that listens for the doorbell of ``CHANGE_CHANNEL``.

    ``wait`` blocks until a notice arrives or the time is up. A notice sent
    while the listener is away (before it listened, or while its connection
    was down) is lost; ``wait`` says so, by returning ``None`` once when it
    had to connect again, so the caller reads the tables instead of trusting
    the silence.
    """

    #: The least time between two attempts to connect again.
    RECONNECT_SECONDS = 1.0

    def __init__(self, address: str) -> None:
        self._address = address
        self._raw: Any = None
        self._next_attempt = 0.0
        self._connect()

    def _connect(self) -> bool:
        import psycopg

        self._next_attempt = time.monotonic() + self.RECONNECT_SECONDS
        try:
            raw = psycopg.connect(self._address, autocommit=True)
            raw.execute(f"LISTEN {CHANGE_CHANNEL}")
        except psycopg.Error:
            self._raw = None
            return False
        self._raw = raw
        return True

    @property
    def listening(self) -> bool:
        return self._raw is not None and not self._raw.closed

    def wait(self, timeout: float) -> bool | None:
        """True on a notice, False on the timeout, None when the listener had been away."""

        import psycopg

        if not self.listening:
            if time.monotonic() >= self._next_attempt:
                self._connect()
            # Away: anything may have happened, and nothing was heard.
            if not self.listening:
                time.sleep(max(0.0, timeout))
            return None
        try:
            # Runs to the end of the batch that arrived (stop_after=1 ends it
            # there): one bell rings for any number of writes, and every
            # notice of the batch is taken, so none is left to wake the next wait.
            heard = False
            for _ in self._raw.notifies(timeout=max(0.0, timeout), stop_after=1):
                heard = True
        except psycopg.Error:
            self.close()
            return None
        return heard

    def close(self) -> None:
        raw, self._raw = self._raw, None
        if raw is not None and not raw.closed:
            try:
                raw.close()
            except Exception:  # noqa: BLE001 - closing a broken connection
                pass
