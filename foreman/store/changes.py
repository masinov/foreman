"""Waiting for the store to change: what a stream or a watch loop sleeps on.

Postgres does not tell a connection that another one committed, so every
committed write rings a doorbell (``NOTIFY``, sent by the connection) and one
direct connection listens for it. The doorbell
carries nothing: the reader then reads the tables, by event number, so a notice
that is lost costs a delay and never an event. The slow poll below is that
delay's bound: a watcher says "read" at least that often, and every
time its listener has been away.
"""

from __future__ import annotations

import time

#: How often a watcher says "read" when it heard nothing: the fallback
#: for a notice sent while the listener was away.
SLOW_POLL_SECONDS = 5.0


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
