"""Server-sent event streams over the store.

A stream holds one store connection and waits for a change (``store.watch_changes``:
the ``NOTIFY`` doorbell and a slow poll), so it runs its query only when another process (the engine,
usually) has committed. Each message carries the event id, which a reconnecting client
sends back as ``Last-Event-ID`` to continue where it stopped.

The generator runs on the server's event loop, with every other request, so it
never touches the database itself: a slow read, or a pool with no connection
free, would stop them all. ``_StreamReader`` does, on a thread of the stream's own (``store/thread.py``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
import time
from typing import Any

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
from ..store.thread import StoreThread
from .context import ApiContext, encode_sse_message, open_shared_store

#: Given the service and the last event id the client has, return the next
#: messages, each ``{"event_id": ..., "payload": ...}``.
MessageSource = Callable[[Services, str | None], list[dict[str, Any]]]


class _StreamReader:
    """One stream's store and watcher, opened, used and closed on the stream's own thread.

    ``close`` can be called at any moment and returns at once (``StoreThread``).
    """

    def __init__(self, db_path: str, next_messages: MessageSource) -> None:
        self._next_messages = next_messages
        self._watcher: Any = None
        self._database = StoreThread(lambda: open_shared_store(db_path), name="foreman-stream")

    async def open(self) -> None:
        await self._database.call(self._open)

    async def read(self, last_event_id: str | None) -> list[tuple[str, bytes]]:
        """The next messages, in order: each one's event id and its encoded text."""

        return await self._database.call(self._read, last_event_id)

    async def wait(self, timeout: float) -> bool:
        """True when there may be something to read; returns within ``timeout``."""

        return await self._database.call(self._wait, timeout)

    def close(self) -> None:
        self._database.close(self._close)

    # What follows runs on the thread.

    def _open(self, store: ForemanStore) -> None:
        self._watcher = store.watch_changes()

    def _read(self, store: ForemanStore, last_event_id: str | None) -> list[tuple[str, bytes]]:
        batch = []
        for message in self._next_messages(Services(store), last_event_id):
            event_id = str(message["event_id"])
            shown = show_actors(store, message["payload"])
            batch.append((event_id, encode_sse_message(shown, event_id=event_id)))
        return batch

    def _wait(self, _: ForemanStore, timeout: float) -> bool:
        return self._watcher.wait(timeout)

    def _close(self, _: ForemanStore) -> None:
        if self._watcher is not None:
            self._watcher.close()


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
