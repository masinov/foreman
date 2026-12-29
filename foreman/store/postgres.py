"""The store's connection to Postgres, on psycopg 3 (ADR-0047 §2).

The store's modules write SQL for Postgres with ``%s`` placeholders (a literal
``%`` is ``%%`` in a statement that has parameters) and read rows by name or
position. ``PostgresConnection`` runs them on a pooled psycopg connection: a
write starts a transaction, taking the writers' lock, that ``commit()`` ends,
ringing the doorbell (``NOTIFY``) for whoever waits on the store; text that
Postgres cannot hold is replaced before it is written. The loaders hand times
back as ISO 8601 text in UTC and JSON as text: that is how Foreman's models
hold them (``rows.py``).

Only ``foreman/store`` imports psycopg.
"""

from __future__ import annotations

import re
import threading
import time
import weakref
from typing import Any, Iterable, Sequence

from ..domain.childenv import register_database_address
from .fragments import BEGIN_WRITE
from .addresses import address_secrets, redacted_address, scrub_secrets  # noqa: F401 - redacted_address is re-exported

#: The channel a committed write rings: a doorbell, not a log. A listener that
#: hears it reads the tables; one that was away reads them anyway (``changes.py``).
CHANGE_CHANNEL = "foreman_changes"

#: The server's type numbers of ``json`` and ``jsonb``.
_JSON_TYPE_OIDS = (114, 3802)

#: Statements that start a transaction when none is open.
_WRITES = re.compile(r"\s*(?:INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


#: The savepoint that a transaction of ``PostgresConnection.hold_together`` is.
_PART = "foreman_part"

_PLACEHOLDER = re.compile(r"%(%|s)")


def numbered_placeholders(sql: str) -> str:
    """A statement written for psycopg (``%s``, ``%%``) as the server reads it (``$1``, ``%``)."""

    count = 0

    def replace(match: "re.Match[str]") -> str:
        nonlocal count
        if match.group(1) == "%":
            return "%"
        count += 1
        return f"${count}"

    return _PLACEHOLDER.sub(replace, sql)


# Postgres's JSON operators (``->>``, ``json_array_elements``)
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


def clean_parameter(value: Any, *, json: bool = False) -> Any:
    """A parameter Postgres can hold: a NUL is replaced, and a JSON document is cleaned.

    ``json`` says the parameter is bound to a JSON column (the server's own
    word for it, ``PostgresConnection._json_parameters``): text that merely
    starts with ``[`` or ``{`` and quotes ``\\u0000`` is left as written.
    """

    if not isinstance(value, str):
        return value
    if "\x00" in value:
        value = value.replace("\x00", "\ufffd")
    if json and "\\u" in value:
        value = clean_json_escapes(value)
    return value


def _may_be_json(value: Any) -> bool:
    return isinstance(value, str) and "\\u" in value and value.lstrip()[:1] in ("{", "[")


class Row(tuple):
    """A result row that reads by column name and by position."""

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


def connection_options(address: str, busy_timeout_seconds: float, read_only: bool = False) -> str:
    """The ``options`` a connection starts with: the address's own, then ours.

    ``timezone=UTC`` is always ours (the loaders read UTC); ``lock_timeout`` is
    ours unless the address names one. Anything else in the address's
    ``options`` (``statement_timeout``, ``search_path``) is kept.
    """

    from psycopg.conninfo import conninfo_to_dict

    given = (conninfo_to_dict(address).get("options") or "").strip()
    ours = ["-c timezone=UTC"]
    if read_only:
        # In the connection's own startup options, so every connection the
        # pool makes (a replacement included) starts read only; a ``SET`` on
        # one pooled connection would not outlast it.
        ours.append("-c default_transaction_read_only=on")
    if "lock_timeout" not in given:
        # 0 would mean "wait forever": the least bound is 1 ms.
        ours.append(f"-c lock_timeout={max(1, int(busy_timeout_seconds * 1000))}")
    return " ".join(part for part in (given, *ours) if part)


#: The longest a connection attempt may take, unless the address names its own
#: ``connect_timeout``: a host that drops packets must not hold a caller for the
#: operating system's two minutes.
CONNECT_TIMEOUT_SECONDS = 10

#: TCP keepalives for every connection we open, unless the address sets them: a
#: half-open connection is noticed in about 25 s instead of never.
KEEPALIVES: dict[str, int] = {
    "keepalives": 1,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 3,
}


def connection_defaults(address: str, connect_timeout: float | None = None) -> dict[str, Any]:
    """The connection parameters we add to ``address``: a connect timeout and keepalives.

    Only those the address does not already set; its own are kept.
    """

    from psycopg.conninfo import conninfo_to_dict

    given = conninfo_to_dict(address)
    wanted: dict[str, Any] = {
        "connect_timeout": max(1, int(connect_timeout or CONNECT_TIMEOUT_SECONDS)),
        **KEEPALIVES,
    }
    return {key: value for key, value in wanted.items() if key not in given}


_SHARED_POOLS: dict[tuple[str, float], Any] = {}
_SHARED_LOCK = threading.Lock()
#: Connections each pool has given to a store and not had back. The pool's own
#: count also holds the connections it is still trying to make, so it cannot
#: tell a pool whose connections are all in use (busy) from one that lost its
#: server (ADR-0047 section 2).
_IN_USE: "weakref.WeakKeyDictionary[Any, int]" = weakref.WeakKeyDictionary()
_IN_USE_LOCK = threading.Lock()


class _Opening:
    """A shared pool being opened: what the callers that waited for it are given."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.pool: Any = None
        self.error: BaseException | None = None


_OPENING: dict[tuple[str, float], _Opening] = {}


def close_shared_pools() -> None:
    """Close every pool ``PostgresConnection(..., shared=True)`` made: a process's end."""

    with _SHARED_LOCK:
        pools = list(_SHARED_POOLS.values())
        _SHARED_POOLS.clear()
    for pool in pools:
        pool.close()


class PostgresConnection:
    """The store's connection: statements run on pooled psycopg connections.

    Connections come from psycopg's pool (ADR-0047 §2), checked when taken, so
    a backend that was killed or restarted is replaced on the next call and
    never fails it. A write transaction keeps one connection from its BEGIN
    to its COMMIT or ROLLBACK; every other statement borrows one for its own
    length (results are read into the cursor, so it is returned at once).
    """

    #: Connections one store may hold at once: its transaction's, and a borrowed one.
    POOL_SIZE = 4
    #: Connections a pool shared by many stores (the dashboard's) may hold: a
    #: few, since every request is short and the server's limit is shared with
    #: the engines and with every other dashboard.
    SHARED_POOL_SIZE = 3
    #: Seconds an idle connection above the pool's one is kept before it is closed.
    SHARED_MAX_IDLE_SECONDS = 10.0
    #: The longest a statement waits for a connection from the pool. A server
    #: that is down makes the wait fail: the pool is dropped and the reason said.
    ACQUIRE_TIMEOUT_SECONDS = 5.0

    def __init__(
        self,
        address: str,
        busy_timeout_seconds: float = 30.0,
        *,
        shared: bool = False,
        read_only: bool = False,
    ) -> None:
        import psycopg
        from psycopg_pool import ConnectionPool

        # Children of this process that are not Foreman never get it, under any name.
        register_database_address(address, address_secrets(address))
        # A shared pool is one per process and address, used by every store that
        # asks for it and closed by ``close_shared_pools``, not by a store.
        self._shared = shared
        self._address = address
        self._busy_timeout_seconds = busy_timeout_seconds
        self._read_only = read_only
        try:
            if shared:
                self._pool = self._shared_pool(ConnectionPool, address, busy_timeout_seconds)
            else:
                self._pool = self._open_pool(
                    ConnectionPool, address, busy_timeout_seconds, self.POOL_SIZE, read_only
                )
        except Exception as exc:  # noqa: BLE001 - said without the password the driver may quote
            # A malformed address makes the driver quote it ("invalid
            # percent-encoded token: ..."), password included.
            message = scrub_secrets(str(exc), [address])
            raise psycopg.OperationalError(message) from None
        # The connection holding the open write transaction, if any.
        self._held: Any = None
        # Whether the open transaction wrote: only a write rings the doorbell.
        self._wrote = False
        # ``hold_together``: every transaction is a part of one that ``settle`` ends.
        self._together = False
        # Whether one of those parts is open, and whether any of them wrote.
        self._in_part = False
        self._parts_wrote = False
        # Told each statement as it runs (a test counts queries with it).
        self._trace: Any = None

    def _shared_pool(self, pool_class: Any, address: str, busy_timeout_seconds: float) -> Any:
        key = (address, float(busy_timeout_seconds))
        with _SHARED_LOCK:
            pool = _SHARED_POOLS.get(key)
            if pool is not None and not pool.closed:
                return pool
            flight = _OPENING.get(key)
            leader = flight is None
            if leader:
                flight = _OPENING[key] = _Opening()
        if not leader:
            # One caller opens the pool and the rest take its outcome, a failure
            # too: a server that hangs costs each caller the one connect timeout
            # (not one after another), and a burst makes one pool, not many.
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.pool
        try:
            # A server that is down raises here and nothing is kept.
            pool = self._open_pool(
                pool_class,
                address,
                busy_timeout_seconds,
                self.SHARED_POOL_SIZE,
                max_idle=self.SHARED_MAX_IDLE_SECONDS,
            )
            with _SHARED_LOCK:
                _SHARED_POOLS[key] = pool
            flight.pool = pool
            return pool
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with _SHARED_LOCK:
                _OPENING.pop(key, None)
            flight.done.set()

    def _acquire(self) -> Any:
        """A connection from the pool, or an error that says why there is none.

        A wait of ``ACQUIRE_TIMEOUT_SECONDS`` that gets nothing asks the server
        directly why. A server that does not answer is down: the pool is
        dropped (it would retry with a growing delay, up to 16 s, and make the
        caller wait for it after the server is back) and the reason said. A
        server that answers while every connection of the pool is in use is
        busy, not down: the caller keeps waiting, up to the busy timeout, as it
        would for the writers' lock. A server that answers while the pool holds
        fewer connections than it may means the pool lost it: a fresh pool is
        opened at once.
        """

        import psycopg
        from psycopg_pool import PoolClosed, PoolTimeout

        # A pool dropped by an earlier outage is replaced, never left closed:
        # the store (an engine's, the CLI's, the dashboard's) works again as
        # soon as the server does.
        if self._pool.closed:
            self._reopen_pool()
        started = time.monotonic()
        deadline = started + max(self.ACQUIRE_TIMEOUT_SECONDS, self._busy_timeout_seconds)
        reopened = False
        while True:
            wait = max(0.0, min(self.ACQUIRE_TIMEOUT_SECONDS, deadline - time.monotonic()))
            try:
                raw = self._pool.getconn(timeout=wait)
            except PoolClosed:
                # Another store sharing the pool dropped it while this one waited.
                if time.monotonic() >= deadline:
                    raise
                self._reopen_pool()
                continue
            except PoolTimeout:
                pass
            else:
                with _IN_USE_LOCK:
                    _IN_USE[self._pool] = _IN_USE.get(self._pool, 0) + 1
                return raw
            down = self._unreachable()
            if down is not None:
                self._drop_pool()
                raise down
            if not self._all_connections_in_use():
                if reopened:
                    raise psycopg.OperationalError(
                        "no connection from a fresh pool although the server answers"
                    )
                self._drop_pool()
                self._reopen_pool()
                reopened = True
                continue
            if time.monotonic() >= deadline:
                raise psycopg.OperationalError(
                    f"no connection from the pool in {time.monotonic() - started:.0f} s: "
                    "all its connections were in use for the whole wait"
                )

    def _all_connections_in_use(self) -> bool:
        with _IN_USE_LOCK:
            return _IN_USE.get(self._pool, 0) >= self._pool.max_size

    def _reopen_pool(self) -> None:
        import psycopg
        from psycopg_pool import ConnectionPool

        try:
            if self._shared:
                self._pool = self._shared_pool(ConnectionPool, self._address, self._busy_timeout_seconds)
            else:
                self._pool = self._open_pool(
                    ConnectionPool,
                    self._address,
                    self._busy_timeout_seconds,
                    self.POOL_SIZE,
                    self._read_only,
                )
        except Exception as exc:  # noqa: BLE001 - said without the password the driver may quote
            raise psycopg.OperationalError(
                scrub_secrets(f"the database is not reachable: {exc}".strip(), [self._address])
            ) from None

    def _putconn(self, raw: Any) -> None:
        # Back to the pool it came from, which a drop may have replaced since.
        pool = getattr(raw, "_pool", None) or self._pool
        with _IN_USE_LOCK:
            if _IN_USE.get(pool, 0) > 0:
                _IN_USE[pool] -= 1
        pool.putconn(raw)

    def _drop_pool(self) -> None:
        pool = self._pool
        with _SHARED_LOCK:
            for key, kept in list(_SHARED_POOLS.items()):
                if kept is pool:
                    del _SHARED_POOLS[key]

        def close() -> None:
            try:
                pool.close(timeout=CONNECT_TIMEOUT_SECONDS + 1)
            except Exception:  # noqa: BLE001 - dropping a pool that is already broken
                pass

        # Its workers may be in a connect to the dead server, for up to the
        # connect timeout: they are waited for off the caller's thread. The
        # pool is marked closed first thing in ``close``, and that is waited
        # for here, so no store takes a connection from it after this returns.
        threading.Thread(target=close, name="foreman-dropped-connections-closing", daemon=True).start()
        until = time.monotonic() + 1.0
        while not pool.closed and time.monotonic() < until:
            time.sleep(0.001)

    #: What a server that is up but full says to one more connection: it is
    #: busy, not down.
    _FULL_SERVER = ("too many clients", "remaining connection slots are reserved")

    def _unreachable(self) -> Exception | None:
        """The error that says the server is down, or None when it answers (busy or full)."""

        import psycopg

        address = self._address
        try:
            psycopg.connect(
                address, autocommit=True, **connection_defaults(address, self.ACQUIRE_TIMEOUT_SECONDS)
            ).close()
        except psycopg.Error as exc:
            if any(words in str(exc) for words in self._FULL_SERVER):
                return None
            return psycopg.OperationalError(
                scrub_secrets(f"the database is not reachable: {exc}".strip(), [address])
            )
        return None

    @staticmethod
    def _open_pool(
        pool_class: Any,
        address: str,
        busy_timeout_seconds: float,
        size: int,
        read_only: bool = False,
        max_idle: float | None = None,
    ) -> Any:
        import psycopg

        defaults = connection_defaults(address)
        # The first connection is made directly: a wrong password, a missing
        # database or a server that is down raises its own error at its own
        # speed. The pool's ``wait`` only says "initialization incomplete".
        psycopg.connect(address, autocommit=True, **defaults).close()
        # Autocommit, with transactions begun and ended here: a read leaves
        # nothing open, and a write is a transaction until ``commit()``.
        pool = pool_class(
            address,
            min_size=1,
            max_size=size,
            **({"max_idle": max_idle} if max_idle is not None else {}),
            open=False,
            check=pool_class.check_connection,
            configure=_register_loaders,
            kwargs={
                "autocommit": True,
                # No statement is prepared on the server (psycopg would after a
                # few runs of one): a plan prepared before a migration added a
                # column fails the statement's next run with "cached plan must
                # not change result type", and a running engine read its tables
                # with such plans (FOR-F44). Each run is planned afresh instead.
                "prepare_threshold": None,
                "row_factory": _row_factory,
                "options": connection_options(address, busy_timeout_seconds, read_only),
                **defaults,
            },
        )
        try:
            # Connecting is not waiting for a lock: a store opened with a short busy
            # timeout still gets the time a loaded server needs to answer.
            pool.open(wait=True, timeout=max(busy_timeout_seconds, CONNECT_TIMEOUT_SECONDS))
        except BaseException:
            pool.close()
            raise
        return pool

    def set_trace_callback(self, callback: Any) -> None:
        self._trace = callback

    @property
    def in_transaction(self) -> bool:
        return self._in_part if self._together else self._held is not None

    def hold_together(self) -> None:
        """From here on nothing commits before :meth:`settle`, which keeps or drops all of it.

        What uses the connection notices nothing: each of its transactions is
        a part of the one held, a savepoint that its ``commit()`` keeps and its
        ``rollback()`` undoes. What it wrote is seen by itself alone, and the
        writers' lock is held from the first write to the end: for a short
        piece of work.
        """

        self._together = True

    def settle(self, *, keep: bool) -> None:
        """End :meth:`hold_together`: commit what its transactions kept, or take it back."""

        if not self._together:
            return
        if self._in_part:
            self.rollback()
        self._together = False
        self._wrote, self._parts_wrote = self._parts_wrote, False
        if keep:
            self.commit()
        else:
            self.rollback()

    def _run_between_parts(self, sql: str, params: Sequence[Any] | None):
        """A statement of no transaction, on the connection held: one that fails undoes itself alone."""

        try:
            return self._held.execute(sql, params)
        except BaseException:
            self._undo_part()
            raise

    def _undo_part(self) -> None:
        try:
            self._held.execute(f"ROLLBACK TO SAVEPOINT {_PART}")
        except Exception:  # noqa: BLE001 - the backend is gone: its transaction went with it
            pass

    def _run(self, sql: str, params: Sequence[Any] | None = None):
        if self._held is not None:
            if self._together and not self._in_part:
                return self._run_between_parts(sql, params)
            return self._held.execute(sql, params)
        raw = self._acquire()
        try:
            return raw.execute(sql, params)
        finally:
            self._putconn(raw)

    def _release(self) -> None:
        held, self._held = self._held, None
        self._wrote = False
        if held is not None:
            self._putconn(held)

    def execute(self, sql: str, params: Sequence[Any] | None = None):
        if params is not None:
            params = self._cleaned(sql, params)
        if self._trace is not None:
            self._trace(sql)
        writes = _WRITES.match(sql) is not None
        if params is None and sql.lstrip()[:5].upper() == "BEGIN":
            return self._begin_write(sql)
        if writes and not self.in_transaction:
            self._begin_write(BEGIN_WRITE)
        if writes:
            self._wrote = True
        return self._run(sql, params)

    def _cleaned(self, sql: str, params: Sequence[Any]) -> tuple[Any, ...]:
        """The parameters as Postgres can hold them; JSON is cleaned only where it is JSON."""

        json_at: set[int] | None = None
        cleaned: list[Any] = []
        for position, value in enumerate(params):
            is_json = False
            if _may_be_json(value):
                if json_at is None:
                    json_at = self._json_parameters(sql)
                is_json = position in json_at
            cleaned.append(clean_parameter(value, json=is_json))
        return tuple(cleaned)

    def _json_parameters(self, sql: str) -> set[int]:
        """The positions of the parameters the server binds to ``json`` or ``jsonb``.

        Asked of the server (a statement prepared and described, then dropped),
        because only it knows what a placeholder stands for. Used for the rare text
        that looks like JSON and holds an escape Postgres refuses.
        """

        if self._held is not None:
            return self._describe(self._held, sql, guarded=True)
        raw = self._acquire()
        try:
            return self._describe(raw, sql, guarded=False)
        finally:
            self._putconn(raw)

    @staticmethod
    def _describe(raw: Any, sql: str, *, guarded: bool) -> set[int]:
        """Describe on ``raw``: the connection of the open transaction (``guarded``), or one borrowed."""

        from psycopg.pq import ExecStatus

        pgconn, name = raw.pgconn, b"foreman_describe"
        # Inside a transaction a statement that fails to prepare would abort the
        # transaction, and the statement the caller meant to run next would fail
        # with "current transaction is aborted" instead of its own error (or
        # not at all, were it fine). A savepoint takes the failure back.
        if guarded:
            pgconn.exec_(b"SAVEPOINT foreman_describe")
        found: set[int] = set()
        try:
            prepared = pgconn.prepare(name, numbered_placeholders(sql).encode())
            if prepared.status != ExecStatus.COMMAND_OK:
                # The statement itself is wrong; running it raises the server's own error.
                if guarded:
                    pgconn.exec_(b"ROLLBACK TO SAVEPOINT foreman_describe")
                return found
            try:
                described = pgconn.describe_prepared(name)
                for position in range(described.nparams):
                    if described.param_type(position) in _JSON_TYPE_OIDS:
                        found.add(position)
            finally:
                pgconn.exec_(b"DEALLOCATE foreman_describe")
        finally:
            if guarded:
                pgconn.exec_(b"RELEASE SAVEPOINT foreman_describe")
        return found

    def _begin_write(self, sql: str):
        """Begin a write transaction holding the writers' lock; a failed wait leaves none open."""

        if self._held is not None:
            if self._together:
                # Its transaction is open, with the lock: this is the next part of it.
                self._in_part = True
                return None
            return self._held.execute(sql)
        raw = self._acquire()
        try:
            cursor = raw.execute(sql)
            if self._together:
                raw.execute(f"SAVEPOINT {_PART}")
        except BaseException:
            try:
                if not raw.closed:
                    raw.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - a broken connection is dropped by the pool
                pass
            self._putconn(raw)
            raise
        self._held = raw
        self._in_part = self._together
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
        if self._together:
            if self._in_part:
                try:
                    self._held.execute(f"RELEASE SAVEPOINT {_PART}")
                    self._held.execute(f"SAVEPOINT {_PART}")
                except BaseException:
                    self.rollback()
                    raise
                self._parts_wrote = self._parts_wrote or self._wrote
            self._in_part = self._wrote = False
            return
        if self._held is not None:
            try:
                if self._wrote:
                    # Delivered when the transaction commits, and not if it rolls
                    # back; one notice however many writes the transaction made.
                    self._held.execute("SELECT pg_notify(%s, '')", (CHANGE_CHANNEL,))
                self._held.execute("COMMIT")
            except BaseException:
                # A failed notice or COMMIT leaves the transaction aborted and
                # the writer lock held: end it before the error goes on.
                try:
                    if not self._held.closed:
                        self._held.execute("ROLLBACK")
                except Exception:  # noqa: BLE001 - a broken connection is dropped by the pool
                    pass
                raise
            finally:
                self._release()
        self._wrote = False

    def rollback(self) -> None:
        if self._together:
            if self._in_part:
                self._undo_part()
            self._in_part = self._wrote = False
            return
        if self._held is not None:
            try:
                self._held.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - the backend is gone: its transaction went with it
                pass
            finally:
                self._release()
        self._wrote = False

    def close(self) -> None:
        self.settle(keep=False)
        self.rollback()
        if not self._shared:
            self._pool.close()

    def __enter__(self) -> "PostgresConnection":
        return self

    def __exit__(self, exc_type: object, *_: object) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


class ChangeListener:
    """One direct connection that listens for the doorbell of ``CHANGE_CHANNEL``.

    ``wait`` blocks until a notice arrives or the time is up. A notice sent
    while the listener is away (before it listened, or while its connection
    was down) is lost; ``wait`` says so, by returning ``None`` while it is away
    and once more when it has connected again, so the caller reads the tables
    instead of trusting the silence.

    The first connection is made at once. A lost one is made again on a thread
    of its own, never in ``wait``: a host that drops packets holds an attempt
    for the connect timeout, and the engine's ticks must not wait for it. The
    attempts back off, from ``RECONNECT_SECONDS`` doubling to
    ``RECONNECT_MAX_SECONDS``, so a server that is down is not called every
    second for as long as it is down.
    """

    #: The least time between two attempts to connect again.
    RECONNECT_SECONDS = 1.0
    #: The most time between two attempts to connect again.
    RECONNECT_MAX_SECONDS = 30.0
    #: The longest one attempt to connect may take: a host that drops packets
    #: is given up on after this.
    CONNECT_TIMEOUT_SECONDS = 3

    def __init__(self, address: str) -> None:
        self._address = address
        self._raw: Any = None
        self._next_attempt = 0.0
        self._failures = 0
        self._closed = False
        # Connected again on the reconnect thread, and not yet said by ``wait``.
        self._back = False
        self._reconnecting: threading.Thread | None = None
        self._connect()

    def _connect(self) -> bool:
        import psycopg

        try:
            raw = psycopg.connect(
                self._address,
                autocommit=True,
                **connection_defaults(self._address, self.CONNECT_TIMEOUT_SECONDS),
            )
            raw.execute(f"LISTEN {CHANGE_CHANNEL}")
        except psycopg.Error:
            self._raw = None
            self._failures += 1
            delay = min(self.RECONNECT_MAX_SECONDS, self.RECONNECT_SECONDS * 2 ** (self._failures - 1))
            # After the attempt: an attempt that takes 3 s must not leave the
            # next one due at once.
            self._next_attempt = time.monotonic() + delay
            return False
        if self._closed:
            raw.close()
            return False
        self._failures = 0
        self._raw = raw
        return True

    def _reconnect(self) -> None:
        # Set before the connection is: ``wait`` must never see it listening
        # without being told it was away (while connecting it is not listening).
        self._back = True
        if not self._connect():
            self._back = False

    @property
    def listening(self) -> bool:
        return self._raw is not None and not self._raw.closed

    def wait(self, timeout: float) -> bool | None:
        """True on a notice, False on the timeout, None when the listener had been away."""

        import psycopg

        if not self.listening:
            running = self._reconnecting is not None and self._reconnecting.is_alive()
            if not running and not self._closed and time.monotonic() >= self._next_attempt:
                self._reconnecting = threading.Thread(
                    target=self._reconnect, name="foreman-listener-reconnect", daemon=True
                )
                self._reconnecting.start()
            # Away: anything may have happened, and nothing was heard.
            time.sleep(max(0.0, timeout))
            return None
        if self._back:
            # Listening again since the last wait: what was sent before is lost.
            self._back = False
            return None
        try:
            # Runs to the end of the batch that arrived (stop_after=1 ends it
            # there): one bell rings for any number of writes, and every
            # notice of the batch is taken, so none is left to wake the next wait.
            heard = False
            for _ in self._raw.notifies(timeout=max(0.0, timeout), stop_after=1):
                heard = True
        except psycopg.Error:
            self.close_connection()
            return None
        return heard

    def close_connection(self) -> None:
        """Drop the connection, to be made again; ``close`` ends the listener."""

        raw, self._raw = self._raw, None
        if raw is not None and not raw.closed:
            try:
                raw.close()
            except Exception:  # noqa: BLE001 - closing a broken connection
                pass

    def close(self) -> None:
        self._closed = True
        self.close_connection()
