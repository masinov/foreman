"""Runs, events, commands and leases in the store, on both engines.

Each case runs on SQLite and, where a Postgres is set up (docs/TESTING.md), on
Postgres (docs/guide/moving-the-store-to-postgres.md, task 3): events numbered
per project in commit order, the doorbell a write rings and the stream that
listens for it, and a lease with a fencing token. Times are compared as
instants: SQLite gives back the text a model wrote, Postgres the same instant
in UTC.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from foreman.api import streaming
from foreman.domain.errors import FencedWriteError, ForemanError
from foreman.domain.leases import generate_lease_token
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.store import ForemanStore, changes

NOW = "2026-03-30T10:00:00.000000Z"


def instant(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text.replace("Z", "+00:00"))


def at(minute: int, second: int = 0) -> str:
    return f"2026-03-30T10:{minute:02d}:{second:02d}.000000Z"


def seed(store: ForemanStore, project_id: str = "p1") -> None:
    store.save_project(Project(
        id=project_id, name=project_id, repo_path=f"/repos/{project_id}",
        workflow_id="development", created_at=NOW, updated_at=NOW,
    ))
    store.save_sprint(Sprint(id=f"s-{project_id}", project_id=project_id, title="S", created_at=NOW))
    store.save_task(Task(
        id=f"t-{project_id}", sprint_id=f"s-{project_id}", project_id=project_id, title="T",
        created_at=NOW,
    ))


def run(run_id: str, project_id: str = "p1", **values: object) -> Run:
    fields: dict[str, object] = dict(
        id=run_id, task_id=f"t-{project_id}", project_id=project_id, role_id="developer",
        workflow_step="develop", agent_backend="claude", status="completed", outcome="done",
        created_at=NOW,
    )
    fields.update(values)
    return Run(**fields)  # type: ignore[arg-type]


def event(event_id: str, project_id: str = "p1", **values: object) -> Event:
    fields: dict[str, object] = dict(
        id=event_id, run_id=None, task_id=None, project_id=project_id, event_type="engine.note",
        timestamp=NOW, payload={},
    )
    fields.update(values)
    return Event(**fields)  # type: ignore[arg-type]


@pytest.fixture
def seeded(store: ForemanStore) -> ForemanStore:
    seed(store)
    return store


@pytest.fixture
def postgres_database(engine: str, database: str) -> str:
    if engine != "postgresql":
        pytest.skip("Postgres only")
    return database


# --- runs ---


def test_a_run_round_trips_and_a_later_save_updates_it(seeded: ForemanStore) -> None:
    saved = seeded.save_run(run("r1", cost_usd=1.25, token_count=10, started_at=at(1)))
    got = seeded.get_run("r1")
    assert got is not None and got.cost_usd == 1.25 and got.token_count == 10
    assert instant(got.started_at) == instant(at(1))
    assert saved.id == "r1"
    seeded.save_run(run("r1", status="failed", outcome="failure"))
    assert seeded.get_run("r1").status == "failed"
    assert len(seeded.list_runs(task_id="t-p1")) == 1


def test_runs_list_oldest_first_and_the_latest_is_the_newest(seeded: ForemanStore) -> None:
    seeded.save_run(run("r-b", created_at=at(2), session_id="x", agent_backend="claude", session_cost_usd=2.0))
    seeded.save_run(run("r-a", created_at=at(1), session_id="x", agent_backend="claude", session_cost_usd=1.0))
    seeded.save_run(run("r-c", created_at=at(3), status="running", outcome=None))
    assert [r.id for r in seeded.list_runs(task_id="t-p1")] == ["r-a", "r-b", "r-c"]
    assert [r.id for r in seeded.list_runs(statuses=("running",))] == ["r-c"]
    assert seeded.get_latest_run("t-p1").id == "r-c"
    assert seeded.latest_session_cost(session_id="x", agent_backend="claude") == 2.0
    assert seeded.get_latest_session_id(task_id="t-p1", role_id="developer", agent_backend="claude") == "x"


def test_a_tasks_runs_page_numbers_attempts_and_reads_event_fields(seeded: ForemanStore) -> None:
    seeded.save_run(run("r1", created_at=at(1)))
    seeded.save_run(run("r2", created_at=at(2)))
    seeded.save_run(run("r3", created_at=at(3), role_id="code_reviewer", workflow_step="review"))
    seeded.save_event(event(
        "e1", run_id="r2", task_id="t-p1", event_type="engine.commit", timestamp=at(2, 1),
        payload={"sha": "abc123"},
    ))
    seeded.save_event(event(
        "e2", run_id="r2", task_id="t-p1", event_type="engine.commit", timestamp=at(2, 2),
        payload={"sha": "def456"},
    ))
    seeded.save_event(event(
        "e3", run_id="r3", task_id="t-p1", event_type="agent.report", timestamp=at(3, 1),
        payload={"report": {"summary": "ok"}},
    ))
    rows, total = seeded.list_task_runs_page(
        "t-p1", limit=10, offset=0, skip_roles=("_builtin:skipped",),
        commit_events=[("engine.commit", "sha")], report_event=("agent.report", "report"),
    )
    assert total == 3
    assert [(r.id, attempt) for r, attempt, _, _ in rows] == [("r3", 1), ("r2", 2), ("r1", 1)]
    by_id = {r.id: (commit, report) for r, _, commit, report in rows}
    assert by_id["r2"][0] == "def456"
    assert by_id["r1"][0] is None
    # The report is JSON text of an object on both engines.
    assert by_id["r3"][1] is None or isinstance(by_id["r3"][1], dict)
    page, total = seeded.list_task_runs_page("t-p1", limit=1, offset=1, skip_roles=("code_reviewer",))
    assert total == 2 and [r.id for r, *_ in page] == ["r1"]


def test_a_sprints_activity_page_lists_runs_and_hand_events(seeded: ForemanStore) -> None:
    from foreman.domain.activity import WhoRule

    seeded.save_run(run("r1", created_at=at(1)))
    seeded.save_event(event(
        "h1", run_id="r1", task_id="t-p1", event_type="human.task_unplanned", timestamp=at(2),
        payload={"reason": "later", "by": "ana"},
    ))
    who = WhoRule(
        user="user", foreman="foreman", user_backends=("human",), user_roles=("human",),
        engine_backends=("builtin",), builtin_prefix="_builtin:",
    )
    rows, total, present = seeded.list_sprint_activity_page(
        "s-p1", limit=10, offset=0, skip_roles=("_builtin:skipped",), skip_outcomes=("skipped",),
        gate_role="gate", hand_events={"human.task_unplanned": "unplanned"}, who=who,
    )
    assert total == 2
    assert [row["id"] for row in rows] == ["h1", "r1"]
    assert rows[0]["outcome"] == "unplanned" and rows[0]["actor"] == "ana"
    assert rows[1]["who"] == "developer"
    assert "developer" in present


def test_pruning_runs_removes_old_terminal_runs_and_their_events(seeded: ForemanStore) -> None:
    seeded.save_run(run("old", created_at=at(1), completed_at=at(1)))
    seeded.save_run(run("new", created_at=at(30), completed_at=at(30)))
    seeded.save_event(event("e-old", run_id="old", task_id="t-p1", timestamp=at(1)))
    assert seeded.prune_old_runs(project_id="p1", older_than=at(10)) == 1
    assert seeded.get_run("old") is None and seeded.get_run("new") is not None
    assert seeded.get_event("e-old") is None


# --- events ---


def test_events_take_the_next_number_of_their_project(store: ForemanStore) -> None:
    seed(store, "p1")
    seed(store, "p2")
    first = store.save_event(event("a", "p1"))
    second = store.save_event(event("b", "p1"))
    other = store.save_event(event("c", "p2"))
    assert (first.seq, second.seq, other.seq) == (1, 2, 1)
    assert store.get_event("b").seq == 2
    assert store.latest_event_number("p1") == 2
    assert store.latest_event_number("none") == 0


def test_an_event_written_again_keeps_its_number(seeded: ForemanStore) -> None:
    seeded.save_event(event("a"))
    seeded.save_event(event("b"))
    again = seeded.save_event(event("a", event_type="engine.changed", payload={"n": 2}))
    assert again.seq == 1
    got = seeded.get_event("a")
    assert got.seq == 1 and got.event_type == "engine.changed" and got.payload == {"n": 2}
    assert seeded.save_event(event("c")).seq == 3


def test_an_event_for_no_project_is_refused(store: ForemanStore) -> None:
    with pytest.raises(ForemanError):
        store.save_event(event("a", "ghost"))
    assert store.get_event("a") is None


def test_a_rolled_back_event_leaves_no_gap(seeded: ForemanStore) -> None:
    with pytest.raises(RuntimeError):
        with seeded.atomic():
            seeded.save_event(event("a"))
            raise RuntimeError("no")
    assert seeded.save_event(event("b")).seq == 1


def test_events_read_by_number_after_the_last_one_seen(seeded: ForemanStore) -> None:
    for name in "abcd":
        seeded.save_event(event(name))
    assert [e.id for e in seeded.list_events_after_number("p1", 0)] == ["a", "b", "c", "d"]
    assert [e.id for e in seeded.list_events_after_number("p1", 2)] == ["c", "d"]
    assert [e.id for e in seeded.list_events_after_number("p1", 2, limit=1)] == ["c"]
    assert seeded.list_events_after_number("p1", 4) == []


def test_event_cursors_continue_from_an_event_by_its_number(seeded: ForemanStore) -> None:
    seeded.save_run(run("r1"))
    # Written out of time order: the number says what committed after what.
    seeded.save_event(event("late", run_id="r1", task_id="t-p1", timestamp=at(9)))
    seeded.save_event(event("early", run_id="r1", task_id="t-p1", timestamp=at(1)))
    seeded.save_event(event("mid", run_id="r1", task_id="t-p1", timestamp=at(5)))
    assert [e.id for e in seeded.list_events(task_id="t-p1")] == ["early", "mid", "late"]
    assert [e.id for e in seeded.list_events(task_id="t-p1", after_event_id="late")] == ["early", "mid"]
    assert [e.id for e in seeded.list_events(project_id="p1", after_event_id="early", limit=1)] == ["mid"]
    assert seeded.list_events(after_event_id="nope") == []
    # The newest are the last committed (the highest numbers), whatever their times say.
    assert [e.id for e in seeded.list_recent_events(task_id="t-p1", limit=2)] == ["early", "mid"]
    assert seeded.latest_task_event("t-p1", "engine.note").id == "late"
    assert seeded.has_event(task_id="t-p1", event_type="engine.note")
    assert seeded.get_latest_event_timestamp("r1") is not None


def test_sprint_events_in_display_order_and_by_cursor(seeded: ForemanStore) -> None:
    seeded.save_run(run("r1"))
    seeded.save_event(event("t1", run_id="r1", task_id="t-p1", timestamp=at(1)))
    seeded.save_event(event("s1", sprint_id="s-p1", event_type="sprint.started", timestamp=at(2)))
    seeded.save_event(event("t2", run_id="r1", task_id="t-p1", timestamp=at(3)))
    assert [e.id for e in seeded.list_sprint_events("s-p1")] == ["t1", "s1", "t2"]
    assert [e.id for e in seeded.list_sprint_events("s-p1", after_event_id="t1")] == ["s1", "t2"]
    assert [e.id for e in seeded.list_sprint_events("s-p1", before_event_id="t2")] == ["t1", "s1"]
    assert [e.id for e in seeded.list_sprint_events("s-p1", before_event_id="t2", limit=1)] == ["s1"]
    assert [e.id for e in seeded.list_recent_sprint_events("s-p1", limit=2)] == ["s1", "t2"]
    assert [e.id for e in seeded.list_sprint_events("s-p1", event_types=["sprint.started"])] == ["s1"]


def test_pruning_events_keeps_a_sprints_own(seeded: ForemanStore) -> None:
    seeded.save_event(event("old", timestamp=at(1)))
    seeded.save_event(event("mark", sprint_id="s-p1", event_type="sprint.started", timestamp=at(1)))
    seeded.save_event(event("new", timestamp=at(30)))
    assert seeded.prune_old_events(project_id="p1", older_than=at(10)) == 1
    assert {e.id for e in seeded.list_events(project_id="p1")} == {"mark", "new"}


def test_a_merge_event_is_recorded_as_the_tasks_merge(seeded: ForemanStore) -> None:
    seeded.save_run(run("r1", role_id="_builtin:merge", workflow_step="merge", agent_backend="builtin"))
    seeded.save_event(event(
        "m1", run_id="r1", task_id="t-p1", event_type="engine.merge", timestamp=at(1),
        payload={"sha": "abc", "target_before": "def"},
    ))
    recorded = seeded._connection.execute(
        "SELECT event_id, sha, target_before FROM task_merges"
    ).fetchall()
    assert [tuple(row) for row in recorded] == [("m1", "abc", "def")]


def test_two_writers_number_without_gaps_and_a_reader_never_skips(database: str) -> None:
    """Two writers, each holding its transaction open a while; a reader reading after the last number.

    A writer takes its number, waits, and commits. The other cannot take the
    next number before that commit (the project row's lock), so a number never
    commits after a higher one, and the reader that goes on from the last
    number it saw finds each event in turn.
    """

    with ForemanStore(database) as setup:
        seed(setup)
    per_writer = 6
    stop = threading.Event()
    errors: list[BaseException] = []

    def writer(name: str) -> None:
        try:
            with ForemanStore(database) as mine:
                for index in range(per_writer):
                    with mine.atomic():
                        mine.save_event(event(f"{name}-{index}"))
                        time.sleep(0.02)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    seen: list[int] = []

    def reader() -> None:
        try:
            with ForemanStore(database) as mine:
                last = 0
                while True:
                    done = stop.is_set()
                    for item in mine.list_events_after_number("p1", last):
                        seen.append(item.seq)
                        last = item.seq
                    if done:
                        return
                    time.sleep(0.003)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    reading = threading.Thread(target=reader)
    writers = [threading.Thread(target=writer, args=(name,)) for name in ("a", "b")]
    reading.start()
    for thread in writers:
        thread.start()
    for thread in writers:
        thread.join()
    stop.set()
    reading.join()
    assert not errors, errors
    total = 2 * per_writer
    assert seen == list(range(1, total + 1))


# --- the doorbell and the stream (Postgres) ---


def test_a_write_rings_the_doorbell_and_the_listener_hears_it(postgres_database: str, monkeypatch) -> None:
    monkeypatch.setattr(changes, "SLOW_POLL_SECONDS", 60.0)
    with ForemanStore(postgres_database) as writer, ForemanStore(postgres_database) as listening:
        seed(writer)
        watcher = listening.watch_changes()
        try:
            assert watcher.wait(0.2) is False
            timer = threading.Timer(0.3, lambda: writer.save_event(event("a")))
            timer.start()
            started = time.monotonic()
            assert watcher.wait(10.0) is True
            assert time.monotonic() - started < 3.0
            timer.join()
        finally:
            watcher.close()


def test_a_rolled_back_write_rings_nothing(postgres_database: str, monkeypatch) -> None:
    monkeypatch.setattr(changes, "SLOW_POLL_SECONDS", 60.0)
    with ForemanStore(postgres_database) as writer, ForemanStore(postgres_database) as listening:
        seed(writer)
        watcher = listening.watch_changes()
        try:
            with pytest.raises(RuntimeError):
                with writer.atomic():
                    writer.save_event(event("a"))
                    raise RuntimeError("no")
            assert watcher.wait(0.5) is False
        finally:
            watcher.close()


def test_data_version_moves_on_a_commit_on_both_engines(database: str) -> None:
    with ForemanStore(database) as reader, ForemanStore(database) as writer:
        seed(writer)
        reader.data_version()
        before = reader.data_version()
        time.sleep(0.2)
        writer.save_event(event("a"))
        deadline = time.monotonic() + 3
        while reader.data_version() == before and time.monotonic() < deadline:
            time.sleep(0.05)
        assert reader.data_version() != before


class _Request:
    headers: dict[str, str] = {}

    def __init__(self) -> None:
        self.left = False

    async def is_disconnected(self) -> bool:
        return self.left


def _follow_stream(database: str, write, *, wait_for: int = 1, limit: float = 8.0):
    """Open the stream on a project's events, make ``write`` happen, return what arrived and when."""

    arrived: list[tuple[str, float]] = []

    def next_messages(api, last_event_id):
        last = int(last_event_id or 0)
        return [
            {"event_id": str(item.seq), "payload": {"id": item.id}}
            for item in api.store.list_events_after_number("p1", last)
        ]

    async def main() -> float:
        request = _Request()
        response = streaming.event_stream_response(
            SimpleNamespace(db_path=database), request, after=None, next_messages=next_messages
        )
        wrote_at = 0.0

        async def write_later() -> None:
            nonlocal wrote_at
            await asyncio.sleep(0.6)
            wrote_at = time.monotonic()
            await asyncio.to_thread(write)

        writing = asyncio.ensure_future(write_later())
        deadline = time.monotonic() + limit
        async for chunk in response.body_iterator:
            text = chunk.decode() if isinstance(chunk, bytes) else chunk
            if '"id"' in text:
                arrived.append((text, time.monotonic()))
                if len(arrived) >= wait_for:
                    break
            if time.monotonic() > deadline:
                break
        request.left = True
        await response.body_iterator.aclose()
        await writing
        return wrote_at

    wrote = asyncio.run(main())
    return arrived, wrote


def test_a_write_wakes_the_stream_without_waiting_for_the_poll(postgres_database: str, monkeypatch) -> None:
    monkeypatch.setattr(changes, "SLOW_POLL_SECONDS", 60.0)
    with ForemanStore(postgres_database) as setup:
        seed(setup)

    def write() -> None:
        with ForemanStore(postgres_database) as writer:
            writer.save_event(event("a"))

    arrived, wrote = _follow_stream(postgres_database, write)
    assert len(arrived) == 1, "the stream delivered nothing"
    # The slow poll is a minute away: only the doorbell can have woken it.
    assert arrived[0][1] - wrote < 3.0


def test_the_poll_delivers_when_the_listener_is_away(postgres_database: str, monkeypatch) -> None:
    # A listener that never hears: connected, deaf. The slow poll must carry the event.
    monkeypatch.setattr(changes, "SLOW_POLL_SECONDS", 1.0)
    from foreman.store import postgres

    monkeypatch.setattr(postgres.ChangeListener, "wait", lambda self, timeout: (time.sleep(timeout), False)[1])
    with ForemanStore(postgres_database) as setup:
        seed(setup)

    def write() -> None:
        with ForemanStore(postgres_database) as writer:
            writer.save_event(event("a"))

    arrived, wrote = _follow_stream(postgres_database, write)
    assert len(arrived) == 1, "the poll delivered nothing"
    assert arrived[0][1] - wrote < 4.0


def test_the_poll_delivers_when_the_listener_cannot_connect(postgres_database: str, monkeypatch) -> None:
    from foreman.store import postgres

    monkeypatch.setattr(postgres.ChangeListener, "_connect", lambda self: False)
    with ForemanStore(postgres_database) as setup:
        seed(setup)

    def write() -> None:
        with ForemanStore(postgres_database) as writer:
            writer.save_event(event("a"))

    arrived, _ = _follow_stream(postgres_database, write)
    assert len(arrived) == 1


def test_the_stream_follows_events_on_sqlite_too(engine: str, database: str) -> None:
    if engine != "sqlite":
        pytest.skip("SQLite only")
    with ForemanStore(database) as setup:
        seed(setup)

    def write() -> None:
        with ForemanStore(database) as writer:
            writer.save_event(event("a"))

    arrived, _ = _follow_stream(database, write)
    assert len(arrived) == 1


# --- commands ---


def test_commands_queue_in_order_and_move_through_their_states(seeded: ForemanStore) -> None:
    first = seeded.enqueue_engine_command(project_id="p1", command="run_task", requested_by="ana", task_id="t-p1")
    time.sleep(0.002)
    second = seeded.enqueue_engine_command(project_id="p1", command="pause", requested_by="ana")
    assert seeded.get_engine_command(first.id).status == "pending"
    assert seeded.next_pending_engine_command("p1").id == first.id
    assert [c.id for c in seeded.list_engine_commands("p1")] == [second.id, first.id]
    assert seeded.run_requested_task_ids("p1") == {"t-p1"}
    acked = seeded.mark_engine_command(first.id, "acknowledged")
    assert acked.status == "acknowledged" and acked.acknowledged_at is not None
    assert seeded.run_requested_task_ids("p1") == {"t-p1"}
    done = seeded.mark_engine_command(first.id, "completed", detail="started")
    assert done.completed_at is not None and done.result_detail == "started"
    assert seeded.run_requested_task_ids("p1") == set()
    assert seeded.next_pending_engine_command("p1").id == second.id
    assert [c.id for c in seeded.list_engine_commands("p1", status="pending")] == [second.id]
    assert seeded.mark_engine_command("missing", "completed") is None
    with pytest.raises(ValueError):
        seeded.enqueue_engine_command(project_id="p1", command="nonsense", requested_by="ana")


def test_a_queued_command_wakes_a_waiting_engine(database: str) -> None:
    with ForemanStore(database) as writer, ForemanStore(database) as engine:
        seed(writer)
        engine.data_version()
        before = engine.data_version()
        time.sleep(0.2)
        writer.enqueue_engine_command(project_id="p1", command="pause", requested_by="ana")
        deadline = time.monotonic() + 3
        while engine.data_version() == before and time.monotonic() < deadline:
            time.sleep(0.05)
        assert engine.next_pending_engine_command("p1") is not None
        assert engine.data_version() != before


# --- leases ---


def acquire(store: ForemanStore, holder: str, *, resource: str = "t-p1", kind: str = "task", seconds: float = 300.0):
    return store.acquire_lease(
        project_id="p1", resource_type=kind, resource_id=resource, holder_id=holder,
        lease_token=generate_lease_token(), duration_seconds=seconds,
    )


def test_a_lease_is_taken_renewed_and_released_by_its_holder(seeded: ForemanStore) -> None:
    token = generate_lease_token()
    lease = seeded.acquire_lease(
        project_id="p1", resource_type="task", resource_id="t-p1", holder_id="a",
        lease_token=token, duration_seconds=60,
    )
    assert lease is not None and lease.fencing_token == 1 and lease.status == "active"
    assert instant(lease.expires_at) > instant(lease.acquired_at)
    assert acquire(seeded, "b") is None, "an active lease holds the resource"
    renewed = seeded.renew_lease(
        project_id="p1", resource_type="task", resource_id="t-p1", holder_id="a",
        lease_token=token, duration_seconds=600,
    )
    assert renewed is not None and instant(renewed.expires_at) > instant(lease.expires_at)
    assert seeded.renew_lease(
        project_id="p1", resource_type="task", resource_id="t-p1", holder_id="a",
        lease_token="wrong",
    ) is None
    assert not seeded.release_lease(
        project_id="p1", resource_type="task", resource_id="t-p1", holder_id="b", lease_token=token
    )
    assert seeded.release_lease(
        project_id="p1", resource_type="task", resource_id="t-p1", holder_id="a", lease_token=token
    )
    assert seeded.get_lease(lease.id).status == "released" and seeded.get_lease(lease.id).released_at
    assert seeded.get_active_lease(project_id="p1", resource_type="task", resource_id="t-p1") is None


def test_a_lease_expires_on_the_databases_clock(seeded: ForemanStore) -> None:
    clock = seeded._connection.execute(f"SELECT {seeded._dialect.clock_now}").fetchone()[0]
    lease = acquire(seeded, "a", seconds=120)
    assert abs((instant(lease.acquired_at) - instant(clock)).total_seconds()) < 5
    assert abs((instant(lease.expires_at) - instant(lease.acquired_at)).total_seconds() - 120) < 1
    short = acquire(seeded, "a", resource="t2", seconds=0.0)
    time.sleep(0.01)
    assert seeded.expire_resource_leases(project_id="p1", resource_type="task", resource_id="t2") == 1
    assert seeded.get_lease(short.id).status == "expired"
    # The first, with time left, is not touched.
    assert seeded.expire_resource_leases(project_id="p1", resource_type="task", resource_id="t-p1") == 0


def test_an_expired_lease_cannot_be_renewed_and_frees_the_resource(seeded: ForemanStore) -> None:
    token = generate_lease_token()
    lease = seeded.acquire_lease(
        project_id="p1", resource_type="task", resource_id="t-p1", holder_id="a",
        lease_token=token, duration_seconds=0.0,
    )
    time.sleep(0.01)
    assert seeded.renew_lease(
        project_id="p1", resource_type="task", resource_id="t-p1", holder_id="a", lease_token=token
    ) is None
    assert seeded.get_lease(lease.id).status == "expired"
    taken = acquire(seeded, "b")
    assert taken is not None and taken.fencing_token == 2


def test_fencing_tokens_rise_for_each_resource(seeded: ForemanStore) -> None:
    tokens = []
    for holder in ("a", "b", "c"):
        lease = acquire(seeded, holder)
        tokens.append(lease.fencing_token)
        seeded.expire_resource_leases(project_id="p1", resource_type="task", resource_id="t-p1", force=True)
    assert tokens == [1, 2, 3]
    assert acquire(seeded, "a", resource="p1", kind="engine").fencing_token == 1


def test_leases_expire_by_heartbeat_age_and_by_holder(seeded: ForemanStore) -> None:
    acquire(seeded, "a", resource="r1")
    acquire(seeded, "b", resource="r2")
    assert seeded.expire_leases(holder_id="a") == 1
    time.sleep(0.01)
    assert seeded.expire_leases(older_than_seconds=0) == 1
    assert {lease.status for lease in seeded.list_leases()} == {"expired"}
    assert acquire(seeded, "c", resource="r3") is not None
    assert seeded.expire_leases(older_than_seconds=3600) == 0
    assert [lease.holder_id for lease in seeded.list_leases(status="active")] == ["c"]


def test_the_engine_lock_view_has_no_token(seeded: ForemanStore) -> None:
    acquire(seeded, "engine-1", resource="p1", kind="engine")
    view = seeded.get_engine_lock("p1")
    assert view is not None and view.holder_id == "engine-1"
    assert not hasattr(view, "lease_token")


def test_a_stale_lease_holders_write_is_refused_by_its_token(seeded: ForemanStore) -> None:
    seeded.save_task(Task(id="t9", sprint_id="s-p1", project_id="p1", title="Held", created_at=NOW))
    old = acquire(seeded, "engine-a", resource="t9")
    assert old.fencing_token == 1
    # engine-a stalls; its lease is taken over.
    seeded.expire_resource_leases(project_id="p1", resource_type="task", resource_id="t9", force=True)
    new = acquire(seeded, "engine-b", resource="t9")
    assert new.fencing_token == 2

    task = seeded.get_task("t9")
    task.status = "in_progress"
    task.branch_name = "by-the-stale-holder"
    with pytest.raises(FencedWriteError):
        seeded.update_task_engine_state(task, fencing_token=old.fencing_token)
    assert seeded.get_task("t9").branch_name != "by-the-stale-holder"

    task.branch_name = "by-the-holder"
    assert seeded.update_task_engine_state(task, fencing_token=new.fencing_token) is True
    assert seeded.get_task("t9").branch_name == "by-the-holder"


def test_two_engines_taking_a_lease_together_one_wins(database: str) -> None:
    with ForemanStore(database) as setup:
        seed(setup)
    results: list[object] = []
    errors: list[BaseException] = []
    start = threading.Barrier(4)

    def take(holder: str) -> None:
        try:
            with ForemanStore(database) as mine:
                start.wait()
                results.append(acquire(mine, holder, resource="p1", kind="engine"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=take, args=(f"h{n}",)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    winners = [lease for lease in results if lease is not None]
    assert len(winners) == 1 and winners[0].fencing_token == 1


def test_a_takeover_waits_for_a_write_in_flight_under_the_old_lease(postgres_database: str) -> None:
    """The writer's own lease row is locked until its write commits: the takeover cannot slip between."""

    with ForemanStore(postgres_database) as setup:
        seed(setup)
        setup.save_task(Task(id="t9", sprint_id="s-p1", project_id="p1", title="Held", created_at=NOW))
        old = acquire(setup, "engine-a", resource="t9")
    order: list[str] = []
    in_write = threading.Event()

    errors: list[BaseException] = []

    def stale_write() -> None:
        try:
            with ForemanStore(postgres_database) as mine:
                task = mine.get_task("t9")
                task.branch_name = "from-a"
                with mine.atomic():
                    mine.update_task_engine_state(task, fencing_token=old.fencing_token)
                    in_write.set()
                    time.sleep(0.5)
                    order.append("write committed")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            in_write.set()

    def takeover() -> None:
        try:
            with ForemanStore(postgres_database) as mine:
                in_write.wait()
                mine.expire_resource_leases(
                    project_id="p1", resource_type="task", resource_id="t9", force=True
                )
                order.append("lease expired")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=stale_write), threading.Thread(target=takeover)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    assert order == ["write committed", "lease expired"]


# --- the first page and the cursor, and one event saved by two writers (FOR-F38) ---


def test_two_writers_saving_the_same_new_event_make_one_event(database: str) -> None:
    """Whether the event exists is asked inside the write transaction: the second writer updates."""

    with ForemanStore(database) as setup:
        seed(setup)
    ids = [f"same-{index}" for index in range(40)]
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def writer(name: str) -> None:
        try:
            with ForemanStore(database) as mine:
                barrier.wait()
                for event_id in ids:
                    mine.save_event(event(event_id, payload={"by": name}))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    with ForemanStore(database) as check:
        saved = check.list_events_after_number("p1", 0)
    assert [e.id for e in saved] == ids
    assert [e.seq for e in saved] == list(range(1, len(ids) + 1)), "one number each, none lost"


def test_the_first_page_goes_by_number_so_the_cursor_repeats_nothing(seeded: ForemanStore) -> None:
    """An event that committed later with an earlier time is in the first page, and not sent again."""

    seeded.save_run(run("r1"))
    seeded.save_event(event("first", timestamp=at(30), run_id="r1", task_id="t-p1"))
    # Committed second, carries an earlier time.
    seeded.save_event(event("second", timestamp=at(10), run_id="r1", task_id="t-p1"))
    pages = {
        "project": seeded.list_recent_events(project_id="p1", limit=10),
        "run": seeded.list_recent_events(run_id="r1", limit=10),
        "task": seeded.list_recent_events(task_id="t-p1", limit=10),
        "sprint": seeded.list_recent_sprint_events("s-p1", limit=10),
    }
    for name, page in pages.items():
        assert [e.id for e in page] == ["first", "second"], name
        cursor = page[-1].id
        assert seeded.list_events(project_id="p1", after_event_id=cursor) == [], name
        assert seeded.list_sprint_events("s-p1", after_event_id=cursor) == [], name
    # A limit takes the newest committed, not the latest by time.
    assert [e.id for e in seeded.list_recent_events(project_id="p1", limit=1)] == ["second"]
    seeded.save_event(event("third", timestamp=at(5), run_id="r1", task_id="t-p1"))
    assert [e.id for e in seeded.list_events(project_id="p1", after_event_id="second")] == ["third"]


def test_load_more_pages_by_number_as_the_first_page_does(seeded: ForemanStore) -> None:
    """An event with a later time but a lower number is not skipped, nor returned twice (review of f83daf8)."""

    seeded.save_run(run("r1"))
    seeded.save_event(event("one", timestamp=at(30), run_id="r1", task_id="t-p1"))
    seeded.save_event(event("two", timestamp=at(10), run_id="r1", task_id="t-p1"))
    seeded.save_event(event("three", timestamp=at(20), run_id="r1", task_id="t-p1"))
    first = seeded.list_recent_sprint_events("s-p1", limit=1)
    assert [e.id for e in first] == ["three"]
    older = seeded.list_sprint_events("s-p1", before_event_id=first[0].id, limit=1)
    assert [e.id for e in older] == ["two"]
    oldest = seeded.list_sprint_events("s-p1", before_event_id=older[0].id, limit=1)
    assert [e.id for e in oldest] == ["one"], "time would have skipped it: it is later than 'two'"
    assert seeded.list_sprint_events("s-p1", before_event_id="one") == []
    assert [e.id for e in seeded.list_sprint_events("s-p1")] == ["one", "two", "three"]
