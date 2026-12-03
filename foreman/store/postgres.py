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
from urllib.parse import urlsplit, urlunsplit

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


def redacted_address(address: str) -> str:
    """The address with its password hidden, for messages and ``foreman db``."""

    parts = urlsplit(address)
    if parts.password is None:
        return address
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{parts.username or ''}:***@{host}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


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
            return super().load(data).astimezone(timezone.utc).isoformat()

    adapters = connection.adapters
    adapters.register_loader("timestamptz", IsoUtcTimestamptz)
    adapters.register_loader("jsonb", TextLoader)
    adapters.register_loader("json", TextLoader)


class PostgresConnection:
    """A psycopg connection that answers the calls the store makes of ``sqlite3``."""

    def __init__(self, address: str) -> None:
        import psycopg

        # Autocommit, with transactions begun and ended here: a read leaves
        # nothing open, and a write is a transaction until ``commit()``.
        self._raw = psycopg.connect(
            address, autocommit=True, row_factory=_row_factory, options="-c timezone=UTC"
        )
        _register_loaders(self._raw)
        # Whether the open transaction wrote: only a write rings the doorbell.
        self._wrote = False

    @property
    def in_transaction(self) -> bool:
        from psycopg.pq import TransactionStatus

        return self._raw.info.transaction_status != TransactionStatus.IDLE

    def execute(self, sql: str, params: Sequence[Any] | None = None):
        if params is not None:
            sql = translate_placeholders(sql)
            params = tuple(params)
        writes = _WRITES.match(sql) is not None
        if writes and not self.in_transaction:
            self._raw.execute("BEGIN")
        if writes:
            self._wrote = True
        return self._raw.execute(sql, params)

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> None:
        for params in seq_of_params:
            self.execute(sql, params)

    def executescript(self, script: str) -> None:
        """Run a script of several statements (no placeholders), as one batch."""

        if self.in_transaction:
            self.commit()
        self._raw.execute(script)

    def commit(self) -> None:
        if self.in_transaction:
            if self._wrote:
                # Delivered when the transaction commits, and not if it rolls
                # back; one notice however many writes the transaction made.
                self._raw.execute("SELECT pg_notify(%s, '')", (CHANGE_CHANNEL,))
            self._raw.execute("COMMIT")
        self._wrote = False

    def rollback(self) -> None:
        if self.in_transaction:
            self._raw.execute("ROLLBACK")
        self._wrote = False

    def close(self) -> None:
        self._raw.close()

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

    def __init__(self, address: str) -> None:
        self._address = address
        self._raw: Any = None
        self._connect()

    def _connect(self) -> bool:
        import psycopg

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
            reconnected = self._connect()
            # Away: anything may have happened, and nothing was heard.
            if not reconnected:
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
