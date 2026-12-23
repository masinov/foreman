"""Server-sent event streams over the store.

A stream holds one store connection and waits for a change (``store.watch_changes``:
the ``NOTIFY`` doorbell and a slow poll), so it runs its query only when another process (the engine,
usually) has committed. Each message carries the event id, which a reconnecting client
sends back as ``Last-Event-ID`` to continue where it stopped.

The generator runs on the server's event loop, with every other request, so it
never touches the database itself: a slow read, or a pool with no connection
free, would stop them all. ``_StreamReader`` does, on a thread of the stream's own.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any, TypeVar

from fastapi import Request
from fastapi.responses import StreamingResponse

from ..services.sprints import (
    STREAM_HEARTBEAT_SECONDS,
    STREAM_POLL_INTERVAL_SECONDS,
)
from ..services import (
    Services,
)
from ..services.actors import show_actors
from ..store import ForemanStore
from .context import ApiContext, encode_sse_message, open_shared_store

#: Given the service and the last event id the client has, return the next
#: messages, each ``{"event_id": ..., "payload": ...}``.
MessageSource = Callable[[Services, str | None], list[dict[str, Any]]]


_T = TypeVar("_T")

#: The thread of every stream whose store and listener are not closed yet. An
#: executor that nothing refers to lets its thread end, and the garbage collector
#: can find an abandoned stream and its executor together, before the
#: generator's ``finally`` asks for the closing: held here, the thread is there to do it.
_OPEN_THREADS: set[ThreadPoolExecutor] = set()


class _StreamReader:
    """One stream's store and watcher, opened, used and closed on one thread of its own.

    The thread is the stream's alone: a read never queues behind the waits of
    other open pages, and calls run one after another in the order they were
    made. So ``close`` can be called at any moment, also when the stream's task
    was cancelled while a call runs: it returns at once, and the thread
    finishes that call, closes what is open and ends. That holds for a stream
    that is garbage-collected too (``_OPEN_THREADS``).
    """

    def __init__(self, db_path: str, next_messages: MessageSource) -> None:
        self._db_path = db_path
        self._next_messages = next_messages
        self._store: ForemanStore | None = None
        self._watcher: Any = None
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="foreman-stream")
        _OPEN_THREADS.add(self._thread)

    async def open(self) -> None:
        await self._call(self._open)

    async def read(self, last_event_id: str | None) -> list[tuple[str, bytes]]:
        """The next messages, in order: each one's event id and its encoded text."""

        return await self._call(self._read, last_event_id)

    async def wait(self, timeout: float) -> bool:
        """True when there may be something to read; returns within ``timeout``."""

        return await self._call(self._wait, timeout)

    def close(self) -> None:
        thread = self._thread
        closing = thread.submit(self._close)
        thread.shutdown(wait=False)
        closing.add_done_callback(lambda _: _OPEN_THREADS.discard(thread))

    async def _call(self, function: Callable[..., _T], *args: Any) -> _T:
        return await asyncio.get_running_loop().run_in_executor(self._thread, function, *args)

    # What follows runs on the thread.

    def _open(self) -> None:
        self._store = open_shared_store(self._db_path)
        self._watcher = self._store.watch_changes()

    def _read(self, last_event_id: str | None) -> list[tuple[str, bytes]]:
        assert self._store is not None
        batch = []
        for message in self._next_messages(Services(self._store), last_event_id):
            event_id = str(message["event_id"])
            shown = show_actors(self._store, message["payload"])
            batch.append((event_id, encode_sse_message(shown, event_id=event_id)))
        return batch

    def _wait(self, timeout: float) -> bool:
        return self._watcher.wait(timeout)

    def _close(self) -> None:
        try:
            if self._watcher is not None:
                self._watcher.close()
        finally:
            if self._store is not None:
                self._store.close()


def event_stream_response(
    ctx: ApiContext,
    request: Request,
    *,
    after: str | None,
    next_messages: MessageSource,
) -> StreamingResponse:
    """Return an SSE response that follows ``next_messages`` until the client leaves.

    ``next_messages`` is called on the stream's own thread, never on the event loop.
    """

    async def event_stream() -> AsyncIterator[bytes]:
        last_event_id = request.headers.get("Last-Event-ID") or after
        last_heartbeat_at = time.monotonic()
        yield b"retry: 1000\n\n"

        reader = _StreamReader(ctx.db_path, next_messages)
        try:
            await reader.open()
            # The first pass reads at once; after that, a pass is a reason to
            # read: the doorbell rang or the slow poll is due.
            changed = True
            while True:
                if await request.is_disconnected():
                    break

                messages = await reader.read(last_event_id) if changed else []
                for last_event_id, text in messages:
                    yield text
                if messages:
                    last_heartbeat_at = time.monotonic()
                elif time.monotonic() - last_heartbeat_at >= STREAM_HEARTBEAT_SECONDS:
                    yield b": keepalive\n\n"
                    last_heartbeat_at = time.monotonic()

                changed = await reader.wait(STREAM_POLL_INTERVAL_SECONDS)
        finally:
            reader.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )
