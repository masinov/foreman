"""Waiting for the store to change: what a stream or a watch loop sleeps on.

SQLite tells a connection that another one committed (``PRAGMA data_version``).
Postgres does not, so every committed write rings a doorbell (``NOTIFY``, from
the connection seam) and one direct connection listens for it. The doorbell
carries nothing: the reader then reads the tables, by event number, so a notice
that is lost costs a delay and never an event. The slow poll below is that
delay's bound: a Postgres watcher says "read" at least that often, and every
time its listener has been away.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Callable

#: How often a Postgres watcher says "read" when it heard nothing: the fallback
#: for a notice sent while the listener was away.
SLOW_POLL_SECONDS = 5.0


class SqliteChangeWatcher:
    """Watches ``PRAGMA data_version`` on a connection of its own.

    Its own, so a stream can wait in a worker thread while the store's
    connection stays with the thread that reads. A ``:memory:`` database has no
    other connection to commit to it; it watches the store's own.
    """

    def __init__(
        self, path: str, fallback: Callable[[], int], tick_seconds: float = 0.05
    ) -> None:
        self._connection: sqlite3.Connection | None = None
        if path != ":memory:":
            self._connection = sqlite3.connect(path, check_same_thread=False)
            self._version = self._own_version
        else:
            self._version = fallback
        self._tick = tick_seconds
        self._seen = self._version()

    def _own_version(self) -> int:
        assert self._connection is not None
        return int(self._connection.execute("PRAGMA data_version").fetchone()[0])

    def wait(self, timeout: float) -> bool:
        """True when another connection committed since the last call, else False after ``timeout``."""

        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            version = self._version()
            if version != self._seen:
                self._seen = version
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(self._tick, remaining))

    def version(self) -> int:
        return self._version()

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None


class PostgresChangeWatcher:
    """Listens for the doorbell; falls back to a slow poll."""

    def __init__(self, address: str, slow_poll_seconds: float | None = None) -> None:
        from .postgres import ChangeListener

        self._listener = ChangeListener(address)
        self._slow_poll = SLOW_POLL_SECONDS if slow_poll_seconds is None else slow_poll_seconds
        self._last_read = time.monotonic()
        self._count = 0

    def wait(self, timeout: float) -> bool:
        """True when the caller should read: a notice, the listener away, or the slow poll due.

        Returns within ``timeout`` (a listener that cannot connect sleeps it
        out) so a caller's own checks, a client that left, keep their pace.
        """

        heard = self._listener.wait(timeout)
        now = time.monotonic()
        if heard is True:
            self._count += 1
        elif heard is False and now - self._last_read < self._slow_poll:
            return False
        self._last_read = now
        return True

    def version(self) -> int:
        """A number that moves when the caller should read; never blocks.

        It moves on a notice, once when the listener has connected again, and
        at the slow poll's pace otherwise (a listener that is away, or a notice
        that was lost). A listener that is away is reconnected here, at most
        once a second.
        """

        heard = self._listener.wait(0.0)
        now = time.monotonic()
        if heard is True or (heard is None and self._listener.listening):
            self._count += 1
            self._last_read = now
        elif now - self._last_read >= self._slow_poll:
            self._count += 1
            self._last_read = now
        return self._count

    def close(self) -> None:
        self._listener.close()


