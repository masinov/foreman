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
from typing import Any, Iterable, Sequence
from urllib.parse import urlsplit, urlunsplit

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

    @property
    def in_transaction(self) -> bool:
        from psycopg.pq import TransactionStatus

        return self._raw.info.transaction_status != TransactionStatus.IDLE

    def execute(self, sql: str, params: Sequence[Any] | None = None):
        if params is not None:
            sql = translate_placeholders(sql)
            params = tuple(params)
        if _WRITES.match(sql) and not self.in_transaction:
            self._raw.execute("BEGIN")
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
            self._raw.execute("COMMIT")

    def rollback(self) -> None:
        if self.in_transaction:
            self._raw.execute("ROLLBACK")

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
