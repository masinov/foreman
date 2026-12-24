"""The manager chat never uses the database on the server's event loop (FOR-377).

The routes are called through the whole application (``off_the_loop_support``)
with Claude Code replaced by a reply the test holds between its parts.
"""

from __future__ import annotations

import asyncio
import gc
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.manager import agent as manager
from foreman.store import ForemanStore, postgres
from off_the_loop_support import Call, held_pool, until, watch_the_database
from sign_in_support import signed_in_dashboard_app

NOW = "2026-03-30T10:00:00.000000Z"
#: Each way a reply starts: the route, and what it is sent.
MESSAGE = ("/api/v1/projects/p1/meta/message", {"message": "hello"})
PLAN = ("/api/v1/projects/p1/meta/message", {"plan": {"kind": "plan_sprint", "sprint_id": "s1"}})
SUPERVISE = ("/api/v1/projects/p1/meta/supervise", {"event_id": "e1"})
REPLIES = [pytest.param(*MESSAGE, id="message"), pytest.param(*SUPERVISE, id="supervise")]


@pytest.fixture
def project(database: str, tmp_path: Path) -> Iterator[str]:
    with ForemanStore(database) as store:
        store.save_project(
            Project(id="p1", name="P", repo_path=str(tmp_path), workflow_id="development", created_at=NOW)
        )
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", goal="G", created_at=NOW))
        store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", created_at=NOW))
        store.save_run(
            Run(
                id="r1", task_id="t1", project_id="p1", role_id="developer", workflow_step="develop",
                agent_backend="claude", status="completed", outcome="done", created_at=NOW,
            )
        )
        store.save_event(
            Event(
                id="e1", run_id="r1", task_id="t1", project_id="p1",
                event_type="engine.attention_needed", timestamp=NOW,
                payload={"trigger": "task_blocked", "task_id": "t1"},
            )
        )
    yield database
    postgres.close_shared_pools()


class HeldReply:
    """A reply in two parts; the second is said when the test lets it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.go_on = asyncio.Event()
        #: Set when the next part is asked for: the database work of the first
        #: is then done, and what is held after that is the second's.
        self.first_part_done = asyncio.Event()
        self.ended = False
        self.env: dict[str, str] = {}

        async def run(session_id: Any, prompt: str, *, env: Any = None, **_: Any) -> Any:
            self.env = env
            try:
                yield {"type": "text_delta", "text": "one "}
                self.first_part_done.set()
                await self.go_on.wait()
                yield {"type": "text_delta", "text": "two"}
                yield {"type": "session", "session_id": "session-1"}
            finally:
                self.ended = True

        monkeypatch.setattr(manager, "_run_claude", run)
        monkeypatch.setattr(manager.shutil, "which", lambda _: "/usr/bin/claude")


def said(call: Call) -> list[dict[str, Any]]:
    return [json.loads(line) for line in call.body.decode().splitlines()]


def turns(database: str) -> list[dict[str, Any]]:
    with ForemanStore(database) as store:
        return store.list_meta_turns("p1")[0]


def session_roles(database: str) -> int:
    with ForemanStore(database) as store:
        return store._connection.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname LIKE %s",
            (_role_prefix(store) + "%",),
        ).fetchone()[0]


def _role_prefix(store: ForemanStore) -> str:
    from foreman.store.session_login import session_role_prefix

    name = store._connection.execute("SELECT current_database()").fetchone()[0]
    return session_role_prefix(name).replace("_", "\\_")


async def nothing_is_left(database: str) -> None:
    await until(
        lambda: not [t for t in threading.enumerate() if t.name.startswith("foreman-manager")],
        "the turn's thread ended",
    )
    assert not any(postgres._IN_USE.values()), "a connection of the pool was not given back"
    assert await asyncio.to_thread(session_roles, database) == 0


@pytest.mark.parametrize("path, sent", REPLIES)
def test_another_request_is_answered_while_a_reply_waits_for_the_database(
    project: str, path: str, sent: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = signed_in_dashboard_app(project)

    async def main() -> None:
        reply = HeldReply(monkeypatch)
        call = Call(app, path, json=sent)
        await until(reply.first_part_done.is_set, "the reply's first part is done")
        with held_pool(project) as held:
            reply.go_on.set()
            # Either the reply waits for a connection, or it stopped this loop
            # until the pool was let go.
            await until(lambda: held.waiting() > 0 or held.released.is_set(), "the reply uses the database")
            other = Call(app, "/")
            await asyncio.wait_for(other.done, 5)
            assert not held.released.is_set(), "the reply held up the event loop"
            assert other.status == 307
            assert not call.done.done()
        await asyncio.wait_for(call.done, 5)
        await nothing_is_left(project)
        # The reply that waited goes on where it was, in order.
        events = said(call)
        assert [event["type"] for event in events] == ["turn", "text_delta", "text_delta", "done"]
        message, answer = await asyncio.to_thread(turns, project)
        assert (events[0]["message_id"], events[0]["reply_id"]) == (message["id"], answer["id"])
        assert (answer["text"], answer["tool_uses"]) == ("one two", [])

    asyncio.run(main())


@pytest.mark.parametrize("path, sent", [*REPLIES, pytest.param(*PLAN, id="plan")])
def test_a_reply_uses_no_database_on_the_event_loop(
    project: str, path: str, sent: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = signed_in_dashboard_app(project)
    on_the_loop, elsewhere = watch_the_database(monkeypatch)

    async def main() -> None:
        HeldReply(monkeypatch).go_on.set()
        call = Call(app, path, json=sent)
        await asyncio.wait_for(call.done, 10)
        assert call.status == 200 and said(call)[-1] == {"type": "done", "session_id": "session-1"}
        await nothing_is_left(project)

    asyncio.run(main())
    assert on_the_loop == []
    assert "PostgresConnection.execute" in elsewhere


def test_a_person_who_goes_while_the_reply_waits_leaves_it_saved_as_cut_short(
    project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = signed_in_dashboard_app(project)

    async def main() -> None:
        reply = HeldReply(monkeypatch)
        call = Call(app, MESSAGE[0], json=MESSAGE[1])
        await until(reply.first_part_done.is_set, "the reply's first part is done")
        with held_pool(project) as held:
            reply.go_on.set()
            await until(lambda: held.waiting() > 0, "the reply waits for the database")
            await call.leave()
            assert not held.released.is_set(), "the request ended only when the database answered"
            assert reply.ended, "Claude Code was left running"
        await nothing_is_left(project)
        answer = (await asyncio.to_thread(turns, project))[1]
        assert answer["text"] == "one two"
        assert answer["tool_uses"] == [{"interrupted": True}]

    asyncio.run(main())


@pytest.mark.parametrize("held_call", ["start_meta_reply", "list_sprints"])
def test_a_person_who_goes_before_the_reply_began_leaves_no_reply_in_progress(
    project: str, held_call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message is stored by a call that runs on after its request ended."""

    entered, go_on = threading.Event(), threading.Event()
    real = getattr(ForemanStore, held_call)

    def held(self: Any, *args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert go_on.wait(5)
        return real(self, *args, **kwargs)

    app = signed_in_dashboard_app(project)
    monkeypatch.setattr(ForemanStore, held_call, held)

    async def main() -> None:
        HeldReply(monkeypatch)
        call = Call(app, MESSAGE[0], json=MESSAGE[1])
        await until(entered.is_set, "the call began")
        await call.leave()
        go_on.set()
        await nothing_is_left(project)
        message, answer = await asyncio.to_thread(turns, project)
        assert message["text"] == "hello"
        assert (answer["text"], answer["tool_uses"]) == ("", [{"interrupted": True}])

    asyncio.run(main())


def test_a_reply_nobody_reads_any_more_is_saved_when_it_is_collected(
    project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server drops a stream it was sending without ending its generator."""

    async def main() -> None:
        HeldReply(monkeypatch)
        with ForemanStore(project) as store:
            found = store.get_project("p1")

        async def suspended_in_a_cycle() -> None:
            stream = manager.process_message(
                "p1", "hello", open_store=lambda: ForemanStore(project), project=found
            )
            assert "turn" in await anext(stream)
            assert "one " in await anext(stream)
            cycle: list[Any] = [stream]
            cycle.append(cycle)

        await suspended_in_a_cycle()
        gc.collect()
        await until(lambda: turns(project)[1]["tool_uses"] == [{"interrupted": True}], "the reply was saved")
        await nothing_is_left(project)
        assert turns(project)[1]["text"] == "one "

    asyncio.run(main())


def test_what_is_refused_is_refused_before_a_reply_starts(project: str) -> None:
    app = signed_in_dashboard_app(project)

    async def answer(path: str, sent: Any) -> tuple[int | None, str]:
        call = Call(app, path, json=sent)
        await asyncio.wait_for(call.done, 5)
        return call.status, json.loads(call.body)["error"]

    async def main() -> None:
        for path, sent in (MESSAGE, SUPERVISE):
            assert (await answer(path.replace("p1", "nope"), sent))[0] == 404
            assert (await answer(path, []))[0] == 400
        assert (await answer(MESSAGE[0], {"plan": {"kind": "plan_sprint", "sprint_id": "nope"}}))[0] == 400
        with ForemanStore(project) as store:
            store.start_meta_reply("p1", text="first")
        for path, sent in (MESSAGE, SUPERVISE):
            assert await answer(path, sent) == (400, manager.MANAGER_BUSY)
        assert [turn["text"] for turn in turns(project)] == ["first", ""]

    asyncio.run(main())
