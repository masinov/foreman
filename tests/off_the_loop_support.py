"""What the tests of "no database on the dashboard's event loop" share (FOR-363, FOR-377).

The dashboard's application is called as its server calls it (ASGI), on the
test's own event loop, and a read or write is held by taking every connection
of the dashboard's shared pool.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from json import dumps
from typing import Any

import pytest

from foreman.api.context import open_store
from foreman.store import postgres

#: How long the pool is held at most: a test that fails must end.
HELD_AT_MOST = 4.0


class Call:
    """One request of the application, its answer followed as it is sent, ended by leaving.

    A GET, or a POST of ``json`` when it is given.
    """

    def __init__(self, app: Any, path: str, headers: dict[str, str] | None = None, *, json: Any = None) -> None:
        self.status: int | None = None
        self.body = b""
        self._left = asyncio.Event()
        self._asked = False
        self._sent = b"" if json is None else dumps(json).encode()
        if json is not None:
            headers = {"Content-Type": "application/json", **(headers or {})}
        self._scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET" if json is None else "POST",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
            "root_path": "", "client": ("127.0.0.1", 1), "server": ("localhost", 80),
            "headers": [(b"host", b"localhost")]
            + [(name.lower().encode(), value.encode()) for name, value in (headers or {}).items()],
        }
        self.done = asyncio.ensure_future(app(self._scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": self._sent, "more_body": False}
        await self._left.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
        else:
            self.body += message.get("body", b"")

    @property
    def event_ids(self) -> list[str]:
        return [line[4:] for line in self.body.decode().splitlines() if line.startswith("id: ")]

    async def leave(self) -> None:
        self._left.set()
        await asyncio.wait_for(self.done, 5)


async def until(condition: Callable[[], bool], what: str, limit: float = 5.0) -> None:
    deadline = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < deadline, f"not in {limit} s: {what}"
        await asyncio.sleep(0.02)


class HeldPool:
    """Every connection of the dashboard's shared pool, taken."""

    def __init__(self, database: str) -> None:
        with open_store(database) as store:
            self._connection = store._connection._raw
        self.pool = self._connection._pool
        self._raws = [self._connection._acquire() for _ in range(self.pool.max_size)]
        self._lock = threading.Lock()
        self.released = threading.Event()

    def release(self) -> None:
        with self._lock:
            raws, self._raws = self._raws, []
        self.released.set()
        for raw in raws:
            self._connection._putconn(raw)

    def waiting(self) -> int:
        return self.pool.get_stats().get("requests_waiting", 0)


@contextmanager
def held_pool(database: str) -> Iterator[HeldPool]:
    held = HeldPool(database)
    # From a thread: a stream that reads on the event loop stops the loop,
    # and nothing on the loop could then let the pool go.
    timer = threading.Timer(HELD_AT_MOST, held.release)
    timer.start()
    try:
        yield held
    finally:
        timer.cancel()
        held.release()


def watch_the_database(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], set[str]]:
    """The database calls made on this thread, the event loop's, from now on, and those made on others."""

    loop_thread = threading.get_ident()
    on_the_loop: list[str] = []
    elsewhere: set[str] = set()

    def watched(owner: type, name: str) -> None:
        real = getattr(owner, name)

        def call(self: Any, *args: Any, **kwargs: Any) -> Any:
            label = f"{owner.__name__}.{name}"
            if threading.get_ident() == loop_thread:
                on_the_loop.append(label)
            else:
                elsewhere.add(label)
            return real(self, *args, **kwargs)

        monkeypatch.setattr(owner, name, call)

    for name in ("__init__", "execute", "close"):
        watched(postgres.PostgresConnection, name)
    for name in ("__init__", "wait", "close"):
        watched(postgres.ChangeListener, name)
    return on_the_loop, elsewhere
