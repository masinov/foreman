"""A live-update stream never uses the database on the server's event loop (FOR-363).

The dashboard's application is called as its server calls it (ASGI), so what
is tested is the route, the sign-in check and the stream together. A stream's
read is held by taking every connection of the dashboard's shared pool.
"""

from __future__ import annotations

import asyncio
import gc
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from foreman.api import streaming
from foreman.api.app import create_dashboard_app
from foreman.api.context import open_store
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.store import ForemanStore, postgres
from sign_in_support import signed_in_dashboard_app

NOW = "2026-03-30T10:00:00.000000Z"
STREAMS = ("/api/v1/projects/p1/stream", "/api/v1/sprints/s1/stream")
#: How long the pool is held at most: a test that fails must end.
HELD_AT_MOST = 4.0


def save_event(database: str, event_id: str) -> None:
    with ForemanStore(database) as store:
        store.save_event(
            Event(
                id=event_id, run_id="r1", task_id="t1", project_id="p1",
                event_type="engine.note", timestamp=NOW, payload={},
            )
        )


@pytest.fixture
def project(database: str) -> Iterator[str]:
    with ForemanStore(database) as store:
        store.save_project(
            Project(id="p1", name="P", repo_path="/repos/p1", workflow_id="development", created_at=NOW)
        )
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", created_at=NOW))
        store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", created_at=NOW))
        store.save_run(
            Run(
                id="r1", task_id="t1", project_id="p1", role_id="developer", workflow_step="develop",
                agent_backend="claude", status="completed", outcome="done", created_at=NOW,
            )
        )
    save_event(database, "e1")
    yield database
    postgres.close_shared_pools()


class Call:
    """One GET of the application, its body followed as it is sent, ended by leaving."""

    def __init__(self, app: Any, path: str, headers: dict[str, str] | None = None) -> None:
        self.status: int | None = None
        self.body = b""
        self._left = asyncio.Event()
        self._asked = False
        self._scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
            "root_path": "", "client": ("127.0.0.1", 1), "server": ("localhost", 80),
            "headers": [(b"host", b"localhost")]
            + [(name.lower().encode(), value.encode()) for name, value in (headers or {}).items()],
        }
        self.done = asyncio.ensure_future(app(self._scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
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


def stream_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("foreman-stream")]


def listeners(database: str) -> int:
    with ForemanStore(database) as store:
        rows = store._connection.execute(
            "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND query LIKE 'LISTEN%%'"
        ).fetchall()
    return len(rows)


async def nothing_is_left(database: str) -> None:
    await until(lambda: not stream_threads(), "the stream's thread ended")
    assert await asyncio.to_thread(listeners, database) == 0
    assert not any(postgres._IN_USE.values()), "a connection of the pool was not given back"


@pytest.mark.parametrize("path", STREAMS)
def test_another_request_is_answered_while_a_streams_read_waits(project: str, path: str) -> None:
    app = signed_in_dashboard_app(project)

    async def main() -> None:
        stream = Call(app, path)
        await until(lambda: stream.event_ids == ["e1"], "the first event arrived")
        with held_pool(project) as held:
            await asyncio.to_thread(save_event, project, "e2")
            # Either the stream's read waits for a connection, or it stopped
            # this loop until the pool was let go.
            await until(lambda: held.waiting() > 0 or held.released.is_set(), "the stream reads")
            other = Call(app, "/")
            await asyncio.wait_for(other.done, 5)
            assert not held.released.is_set(), "the stream's read held up the event loop"
            assert other.status == 307
            assert stream.event_ids == ["e1"]
        # The read that waited goes on where it was.
        await until(lambda: stream.event_ids == ["e1", "e2"], "the second event arrived")
        await stream.leave()
        await nothing_is_left(project)

    asyncio.run(main())


@pytest.mark.parametrize("path", STREAMS)
def test_a_stream_uses_no_database_on_the_event_loop(
    project: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = signed_in_dashboard_app(project)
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

    async def main() -> None:
        stream = Call(app, path)
        await until(lambda: stream.event_ids == ["e1"], "the first event arrived")
        await asyncio.to_thread(save_event, project, "e2")
        await until(lambda: stream.event_ids == ["e1", "e2"], "the second event arrived")
        await stream.leave()
        await until(lambda: "ChangeListener.close" in elsewhere or bool(on_the_loop), "the stream closed")
        await nothing_is_left(project)

    asyncio.run(main())
    assert on_the_loop == []
    assert len(elsewhere) == 6, elsewhere


def test_a_browser_that_goes_while_the_read_waits_ends_the_stream_and_leaves_nothing(project: str) -> None:
    app = signed_in_dashboard_app(project)

    async def main() -> None:
        stream = Call(app, STREAMS[0])
        await until(lambda: stream.event_ids == ["e1"], "the first event arrived")
        with held_pool(project) as held:
            await asyncio.to_thread(save_event, project, "e2")
            await until(lambda: held.waiting() > 0, "the stream's read waits")
            await stream.leave()
            assert not held.released.is_set(), "the stream ended only when its read did"
        await nothing_is_left(project)
        assert stream.event_ids == ["e1"]

    asyncio.run(main())


@pytest.mark.parametrize("held_call", ["_open", "_read"])
def test_a_stream_stopped_during_a_call_closes_what_the_call_opened(
    project: str, held_call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server's own stop cancels the task; the call then runs to its end by itself."""

    entered, go_on = threading.Event(), threading.Event()
    real = getattr(streaming._StreamReader, held_call)

    def held(self: Any, *args: Any) -> Any:
        entered.set()
        assert go_on.wait(5)
        return real(self, *args)

    monkeypatch.setattr(streaming._StreamReader, held_call, held)

    async def connected() -> bool:
        return False

    async def main() -> None:
        response = streaming.event_stream_response(
            SimpleNamespace(db_path=project),  # type: ignore[arg-type]
            SimpleNamespace(headers={}, is_disconnected=connected),  # type: ignore[arg-type]
            after=None,
            next_messages=lambda api, last: api.sprints.list_project_stream_messages("p1"),
        )

        async def follow() -> None:
            async for _ in response.body_iterator:
                pass

        following = asyncio.ensure_future(follow())
        await until(entered.is_set, "the call began")
        following.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(following, 2)
        assert stream_threads(), "the call still runs"
        go_on.set()
        await nothing_is_left(project)

    asyncio.run(main())


def test_a_suspended_stream_that_is_garbage_collected_leaves_nothing(project: str) -> None:
    """The browser stops reading in the middle of a batch, and nothing ends the generator.

    The collector then finds the generator and its reader together, in a cycle:
    the closing must not rest on anything the collector has already let go.
    """

    save_event(project, "e2")

    async def connected() -> bool:
        return False

    async def suspended_in_a_cycle() -> None:
        response = streaming.event_stream_response(
            SimpleNamespace(db_path=project),  # type: ignore[arg-type]
            SimpleNamespace(headers={}, is_disconnected=connected),  # type: ignore[arg-type]
            after=None,
            next_messages=lambda api, last: api.sprints.list_project_stream_messages("p1"),
        )
        chunks = response.body_iterator
        assert await anext(chunks) == b"retry: 1000\n\n"
        assert b"id: e1\n" in await anext(chunks)
        cycle: list[Any] = [response, chunks]
        cycle.append(cycle)

    async def main() -> None:
        gc.disable()  # So that it is the collection below that finds the cycle.
        try:
            await suspended_in_a_cycle()
            assert stream_threads() and await asyncio.to_thread(listeners, project) == 1
            gc.collect()
        finally:
            gc.enable()
        await until(lambda: not stream_threads(), "the stream's thread ended")
        await nothing_is_left(project)
        assert not streaming._OPEN_THREADS

    asyncio.run(main())


def test_a_read_that_fails_ends_the_stream_with_its_error_and_leaves_nothing(project: str) -> None:
    async def connected() -> bool:
        return False

    def fails(api: Any, last: str | None) -> list[dict[str, Any]]:
        api.store.get_event("e1")
        raise RuntimeError("the read failed")

    async def main() -> None:
        response = streaming.event_stream_response(
            SimpleNamespace(db_path=project),  # type: ignore[arg-type]
            SimpleNamespace(headers={}, is_disconnected=connected),  # type: ignore[arg-type]
            after=None,
            next_messages=fails,
        )
        with pytest.raises(RuntimeError, match="the read failed"):
            async for _ in response.body_iterator:
                pass
        await nothing_is_left(project)

    asyncio.run(main())


@pytest.mark.parametrize("path", STREAMS)
def test_a_stream_goes_on_from_the_last_event_the_browser_had_in_order(project: str, path: str) -> None:
    for number in range(2, 7):
        save_event(project, f"e{number}")
    app = signed_in_dashboard_app(project)

    async def main() -> None:
        stream = Call(app, path, {"Last-Event-ID": "e2"})
        await until(lambda: len(stream.event_ids) >= 4, "the events after e2 arrived")
        await asyncio.to_thread(save_event, project, "e7")
        await until(lambda: len(stream.event_ids) >= 5, "the next event arrived")
        await stream.leave()
        assert stream.event_ids == ["e3", "e4", "e5", "e6", "e7"]
        assert stream.body.startswith(b"retry: 1000\n\n")
        datas = [json.loads(line[6:]) for line in stream.body.decode().splitlines() if line.startswith("data: ")]
        assert [data["event"]["id"] for data in datas] == stream.event_ids

    asyncio.run(main())


@pytest.mark.parametrize("path", STREAMS)
def test_who_may_open_a_stream_is_checked_before_it_starts(project: str, path: str) -> None:
    signed_in = signed_in_dashboard_app(project)
    signed_out = create_dashboard_app(project)

    async def status(app: Any, asked: str) -> tuple[int | None, dict[str, Any]]:
        call = Call(app, asked)
        await asyncio.wait_for(call.done, 5)
        return call.status, json.loads(call.body)

    async def main() -> None:
        refused = await status(signed_out, path)
        assert (refused[0], refused[1]["code"]) == (401, "unauthorized")
        missing = await status(signed_in, path.replace("p1", "nope").replace("s1", "nope"))
        assert (missing[0], missing[1]["code"]) == (404, "not_found")
        await nothing_is_left(project)

    asyncio.run(main())
