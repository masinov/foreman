"""Projects, sprints and tasks in the store, on both engines.

Each case runs on SQLite and, where a Postgres is set up (docs/TESTING.md), on
Postgres (docs/guide/moving-the-store-to-postgres.md, task 2). Times are
compared as instants: SQLite gives back the text a model wrote, Postgres the
same instant in UTC.
"""

from __future__ import annotations

import threading
from datetime import datetime

import pytest

from foreman.domain.transitions import move_task
from foreman.domain.blocks import Block
from foreman.domain.frozen import Frozen
from foreman.domain.models import Project, Sprint, Task
from foreman.store import ForemanStore
from foreman.store.sprints import StaleTaskError


def instant(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text.replace("Z", "+00:00"))


NOW = "2026-03-30T10:00:00.000000Z"


def make_project(store: ForemanStore, project_id: str = "p1", **values: object) -> Project:
    fields = dict(
        id=project_id, name=values.pop("name", "Foreman"), repo_path=f"/repos/{project_id}",
        workflow_id="development", created_at=NOW, updated_at=NOW,
    )
    fields.update(values)
    return store.save_project(Project(**fields))  # type: ignore[arg-type]


def make_sprint(store: ForemanStore, sprint_id: str = "s1", project_id: str = "p1", **values: object) -> Sprint:
    fields = dict(id=sprint_id, project_id=project_id, title=f"Sprint {sprint_id}", created_at=NOW)
    fields.update(values)
    return store.save_sprint(Sprint(**fields))  # type: ignore[arg-type]


def make_task(store: ForemanStore, task_id: str = "t1", sprint_id: str = "s1", project_id: str = "p1", **values: object) -> Task:
    fields = dict(id=task_id, sprint_id=sprint_id, project_id=project_id, title=f"Task {task_id}", created_at=NOW)
    fields.update(values)
    return store.save_task(Task(**fields))  # type: ignore[arg-type]


@pytest.fixture
def seeded(store: ForemanStore) -> ForemanStore:
    make_project(store)
    make_sprint(store)
    return store


# --- projects ---


def test_a_project_round_trips_with_its_settings(store: ForemanStore) -> None:
    make_project(store, settings={"labels": ["a", "b"], "n": 3}, autonomy_level="autonomous", spec_path="docs/spec.md")
    got = store.get_project("p1")
    assert got is not None
    assert got.settings == {"labels": ["a", "b"], "n": 3}
    assert got.autonomy_level == "autonomous"
    assert got.spec_path == "docs/spec.md"
    assert instant(got.created_at) == instant(NOW)
    assert store.get_project("nope") is None


def test_saving_a_project_again_updates_it(store: ForemanStore) -> None:
    make_project(store, name="One")
    make_project(store, name="Two", settings={"x": 1})
    assert store.count_projects() == 1
    got = store.get_project("p1")
    assert got is not None and got.name == "Two" and got.settings == {"x": 1}


def test_projects_are_listed_oldest_first_and_found_by_repository(store: ForemanStore) -> None:
    make_project(store, "b", created_at="2026-03-30T11:00:00Z")
    make_project(store, "a", created_at="2026-03-30T11:00:00Z")
    make_project(store, "c", created_at="2026-03-29T11:00:00Z")
    assert [p.id for p in store.list_projects()] == ["c", "a", "b"]
    found = store.find_project_by_repo_path("/repos/a")
    assert found is not None and found.id == "a"
    assert store.find_project_by_repo_path("/elsewhere") is None


def test_a_project_is_refused_an_unknown_autonomy_level(store: ForemanStore) -> None:
    with pytest.raises(Exception):
        make_project(store, autonomy_level="reckless")
    store._connection.rollback()
    assert store.count_projects() == 0


def test_the_activity_token_moves_with_the_project_and_only_with_it(seeded: ForemanStore) -> None:
    store = seeded
    make_project(store, "p2")
    make_sprint(store, "s2", "p2")
    before = store.project_activity_token("p1")
    make_task(store, "other", "s2", "p2")
    assert store.project_activity_token("p1") == before
    make_task(store, "t1")
    after_task = store.project_activity_token("p1")
    assert after_task != before
    store.update_task_engine_state(_moved(store.get_task("t1"), status="in_progress", workflow_current_step="develop"))
    assert store.project_activity_token("p1") != after_task
    assert store.project_activity_token("p1") == store.project_activity_token("p1")
    assert store.project_activity_token("missing")[3:] == (0, 0)


def _moved(task: Task | None, **values: object) -> Task:
    assert task is not None
    for name, value in values.items():
        setattr(task, name, value)
    return task


# --- sprints ---


def test_a_sprint_round_trips(seeded: ForemanStore) -> None:
    make_sprint(seeded, "s2", goal="Ship", status="completed", order_index=4,
                started_at="2026-03-30T10:00:00Z", completed_at="2026-03-31T10:00:00Z")
    got = seeded.get_sprint("s2")
    assert got is not None
    assert (got.goal, got.status, got.order_index, got.kind) == ("Ship", "completed", 4, "sprint")
    assert instant(got.started_at) == instant("2026-03-30T10:00:00Z")
    assert instant(got.completed_at) == instant("2026-03-31T10:00:00Z")
    assert seeded.get_sprint("nope") is None


def test_sprints_are_listed_in_queue_order_without_the_backlog(seeded: ForemanStore) -> None:
    make_sprint(seeded, "s3", order_index=2)
    make_sprint(seeded, "s2", order_index=1)
    seeded.ensure_backlog("p1", created_at=NOW)
    assert [s.id for s in seeded.list_sprints("p1")] == ["s1", "s2", "s3"]
    assert seeded.get_next_planned_sprint("p1").id == "s1"  # type: ignore[union-attr]
    assert seeded.get_next_planned_sprint("p2") is None


def test_one_active_sprint_per_project(seeded: ForemanStore) -> None:
    assert seeded.get_active_sprint("p1") is None
    make_sprint(seeded, "s2", status="active", started_at="2026-03-30T10:00:00Z")
    assert seeded.get_active_sprint("p1").id == "s2"  # type: ignore[union-attr]
    assert seeded.count_active_sprints() == 1
    with pytest.raises(Exception):
        make_sprint(seeded, "s3", status="active", started_at="2026-03-30T11:00:00Z")
    seeded._connection.rollback()
    assert seeded.count_active_sprints() == 1


def test_the_backlog_is_made_once_and_is_not_a_sprint(seeded: ForemanStore) -> None:
    assert seeded.get_backlog("p1") is None
    first = seeded.ensure_backlog("p1", created_at=NOW)
    again = seeded.ensure_backlog("p1", created_at=NOW)
    assert first.id == again.id == "p1-backlog"
    assert first.is_backlog and seeded.get_backlog("p1").id == "p1-backlog"  # type: ignore[union-attr]
    assert seeded.count_active_sprints() == 0


def test_a_backlog_id_that_is_taken_gets_a_numbered_one(seeded: ForemanStore) -> None:
    make_sprint(seeded, "p1-backlog")
    assert seeded.ensure_backlog("p1", created_at=NOW).id == "p1-backlog-2"


def test_tasks_move_between_sprints_to_the_end_and_lose_their_hold(seeded: ForemanStore) -> None:
    make_sprint(seeded, "s2")
    make_task(seeded, "t0", "s2", order_index=0)
    make_task(seeded, "a", paused_at=NOW, paused_by="me", pause_mode="now", block_requested="why")
    make_task(seeded, "b")
    seeded.move_tasks_to_sprint(["b", "a"], from_sprint_id="s1", from_statuses=["todo"], to_sprint_id="s2")
    b, a = seeded.get_task("b"), seeded.get_task("a")
    assert (b.sprint_id, b.order_index, a.sprint_id, a.order_index) == ("s2", 1, "s2", 2)  # type: ignore[union-attr]
    assert a.paused_at is None and a.pause_mode is None and a.block_requested is None  # type: ignore[union-attr]


def test_a_move_that_finds_a_task_changed_moves_nothing(seeded: ForemanStore) -> None:
    make_task(seeded, "a")
    make_task(seeded, "b", status="done")
    new = Sprint(id="s9", project_id="p1", title="New", created_at=NOW)
    with pytest.raises(StaleTaskError) as caught:
        seeded.move_tasks_to_sprint(["a", "b"], from_sprint_id="s1", from_statuses=["todo"],
                                    to_sprint_id="s9", new_sprint=new)
    assert caught.value.task_id == "b"
    assert seeded.get_sprint("s9") is None
    assert seeded.get_task("a").sprint_id == "s1"  # type: ignore[union-attr]


def test_a_move_can_make_its_destination(seeded: ForemanStore) -> None:
    make_task(seeded, "a")
    new = Sprint(id="s9", project_id="p1", title="New", created_at=NOW)
    seeded.move_tasks_to_sprint(["a"], from_sprint_id="s1", from_statuses=["todo"], to_sprint_id="s9", new_sprint=new)
    assert seeded.get_sprint("s9").title == "New"  # type: ignore[union-attr]
    assert seeded.get_task("a").sprint_id == "s9"  # type: ignore[union-attr]


def test_deleting_a_sprint_deletes_its_tasks(seeded: ForemanStore) -> None:
    make_sprint(seeded, "s2")
    make_task(seeded, "a", "s2")
    make_task(seeded, "b")
    assert seeded.delete_sprint("s2") == {"ok": "deleted"}
    assert seeded.get_sprint("s2") is None and seeded.get_task("a") is None
    assert seeded.get_task("b") is not None


# --- tasks ---


def test_a_task_round_trips_every_field(seeded: ForemanStore) -> None:
    made = make_task(
        seeded, "t1", description="d", status="blocked", task_type="fix", priority=2, order_index=3,
        branch_name="feat/x", worktree_path="/w", assigned_role="developer", acceptance_criteria="c1\nc2",
        blocked_reason="why", created_by="agent", depends_on_task_ids=["t0"], workflow_current_step="develop",
        workflow_carried_output="out", step_start_step="develop", step_start_head="abc",
        step_start_dirty={"a.py": "h"}, step_visit_counts={"develop": 2},
        step_failures={"develop": {"m": 1}}, executor_overrides={"develop": {"model": "m"}},
        labels=["x", "y"], source_system="sys", source_ref="r1", source_url="http://u", reporter="rep",
        started_at="2026-03-30T10:30:00Z", paused_at="2026-03-30T10:40:00Z", paused_by="me",
        pause_mode="finish_step", block_requested="because",
    )
    got = seeded.get_task("t1")
    assert got is not None
    for name in (
        "description status task_type priority order_index branch_name worktree_path assigned_role "
        "acceptance_criteria blocked_reason created_by depends_on_task_ids workflow_current_step "
        "workflow_carried_output step_start_step step_start_head step_start_dirty step_visit_counts "
        "step_failures executor_overrides labels source_system source_ref source_url reporter "
        "pause_mode paused_by block_requested task_key"
    ).split():
        assert getattr(got, name) == getattr(made, name), name
    assert instant(got.started_at) == instant("2026-03-30T10:30:00Z")
    assert instant(got.paused_at) == instant("2026-03-30T10:40:00Z")
    assert got.completed_at is None and got.completion_evidence is None
    assert seeded.get_task("nope") is None


def test_task_keys_count_up_and_never_change(seeded: ForemanStore) -> None:
    keys = [make_task(seeded, f"t{n}").task_key for n in range(1, 4)]
    assert keys == ["FOR-1", "FOR-2", "FOR-3"]
    saved = make_task(seeded, "t2", title="Renamed")
    assert saved.task_key == ""  # the object had none; the row keeps its own
    assert seeded.get_task("t2").task_key == "FOR-2"  # type: ignore[union-attr]
    assert make_task(seeded, "t4").task_key == "FOR-4"


def test_a_key_already_taken_is_skipped(seeded: ForemanStore) -> None:
    make_task(seeded, "x", task_key="FOR-1")
    assert make_task(seeded, "y").task_key == "FOR-2"


def test_keys_are_found_in_any_case_within_a_project(seeded: ForemanStore) -> None:
    make_project(seeded, "p2")
    make_sprint(seeded, "s2", "p2")
    make_task(seeded, "a")
    make_task(seeded, "b", "s2", "p2")
    assert [t.id for t in seeded.find_tasks_by_key("for-1")] == ["a", "b"]
    assert [t.id for t in seeded.find_tasks_by_key(" FOR-1 ", project_id="p2")] == ["b"]
    assert seeded.find_tasks_by_key("") == []


def test_keyless_tasks_are_given_keys_when_the_store_opens(seeded: ForemanStore) -> None:
    for task_id in ("a", "b"):
        make_task(seeded, task_id)
    with seeded._connection:
        seeded._connection.execute("UPDATE tasks SET task_key = ''")
    seeded._backfill_task_keys()
    assert sorted(t.task_key for t in seeded.list_tasks()) == ["FOR-3", "FOR-4"]


def test_tasks_are_listed_by_priority_order_and_age(seeded: ForemanStore) -> None:
    make_sprint(seeded, "s2")
    make_task(seeded, "c", priority=-1)
    make_task(seeded, "b", order_index=1)
    make_task(seeded, "a", order_index=1, created_at="2026-03-29T10:00:00Z")
    make_task(seeded, "z", "s2", status="done")
    assert [t.id for t in seeded.list_tasks()] == ["z", "a", "b", "c"]
    assert [t.id for t in seeded.list_tasks(sprint_id="s1")] == ["a", "b", "c"]
    assert [t.id for t in seeded.list_tasks(status="done")] == ["z"]
    assert [t.id for t in seeded.list_tasks(statuses=["done", "todo"], project_id="p1")] == ["z", "a", "b", "c"]
    with pytest.raises(ValueError):
        seeded.list_tasks(status="done", statuses=["todo"])


def test_the_next_order_index_and_the_counts(seeded: ForemanStore) -> None:
    assert seeded.next_task_order_index("s1") == 0
    make_task(seeded, "a", order_index=4)
    make_task(seeded, "b", status="done")
    assert seeded.next_task_order_index("s1") == 5
    counts = seeded.task_counts(project_id="p1", sprint_id="s1")
    assert counts["todo"] == 1 and counts["done"] == 1 and counts["blocked"] == 0


def test_the_best_task_for_a_branch_is_the_live_one(seeded: ForemanStore) -> None:
    make_task(seeded, "old", status="done", branch_name="b", created_at="2026-03-30T12:00:00Z")
    make_task(seeded, "live", status="in_progress", branch_name="b", created_at="2026-03-30T09:00:00Z")
    assert seeded.find_task_by_branch(project_id="p1", branch_name="b").id == "live"  # type: ignore[union-attr]
    assert seeded.find_task_by_branch(project_id="p1", branch_name="none") is None


def test_a_task_is_found_by_its_source_once(seeded: ForemanStore) -> None:
    make_task(seeded, "first", source_system="sys", source_ref="r")
    make_task(seeded, "second", source_system="sys", source_ref="r")
    assert seeded.find_task_by_source(project_id="p1", source_system="sys", source_ref="r").id == "first"  # type: ignore[union-attr]
    assert seeded.find_task_by_source(project_id="p1", source_system="", source_ref="r") is None


def test_the_engine_writes_its_columns_and_leaves_a_cancelled_task_alone(seeded: ForemanStore) -> None:
    make_task(seeded, "a", title="Mine")
    task = seeded.get_task("a")
    assert task is not None
    seeded.save_task(_moved(seeded.get_task("a"), title="Edited by a person"))
    task.status, task.step_visit_counts = "in_progress", {"test": 1}
    move_task(task, "test", made_by="step", outcome="start")
    task.completion_evidence = None
    assert seeded.update_task_engine_state(task) is True
    got = seeded.get_task("a")
    assert (got.status, got.workflow_current_step, got.step_visit_counts, got.title) == (  # type: ignore[union-attr]
        "in_progress", "test", {"test": 1}, "Edited by a person",
    )
    with seeded._connection:
        seeded._connection.execute("UPDATE tasks SET status = 'cancelled' WHERE id = 'a'")
    task.status = "done"
    assert seeded.update_task_engine_state(task) is False
    assert seeded.get_task("a").status == "cancelled"  # type: ignore[union-attr]
    assert seeded.update_task_engine_state(_moved(Task(id="x", sprint_id="s1", project_id="p1", title="t"))) is None


def test_the_frozen_record_is_replaced_only_if_unchanged(seeded: ForemanStore) -> None:
    make_task(seeded, "a")
    expected = seeded.frozen_record("a")
    assert expected is not None
    changed = Frozen(files=("a.py",), commit="abc", step="develop")
    assert seeded.replace_frozen("a", expected=expected, frozen=changed) is True
    assert seeded.get_task("a").frozen.files == ("a.py",)  # type: ignore[union-attr]
    # The record is no longer the text the writer read.
    assert seeded.replace_frozen("a", expected=expected, frozen=Frozen()) is False
    assert seeded.get_task("a").frozen.files == ("a.py",)  # type: ignore[union-attr]
    assert seeded.frozen_record("missing") is None
    with seeded._connection:
        seeded._connection.execute("UPDATE tasks SET status = 'cancelled' WHERE id = 'a'")
    assert seeded.replace_frozen("a", expected=seeded.frozen_record("a"), frozen=changed) is False


def test_an_answer_is_claimed_once(seeded: ForemanStore) -> None:
    make_task(seeded, "a", status="blocked", blocked_reason="Waiting for an answer",
              block=Block(kind="question", step="develop", resume_at="develop"))
    assert seeded.claim_answered_question("a") is True
    assert seeded.claim_answered_question("a") is False
    got = seeded.get_task("a")
    assert got.status == "in_progress" and got.blocked_reason is None  # type: ignore[union-attr]


def test_deleting_a_task_deletes_what_hangs_off_it(seeded: ForemanStore) -> None:
    make_task(seeded, "a")
    make_task(seeded, "b")
    assert seeded.delete_task("a") == {"ok": "deleted"}
    assert seeded.get_task("a") is None and seeded.get_task("b") is not None


def test_a_merge_recorded_before_the_task_had_a_key_is_recorded_when_it_has_one(seeded: ForemanStore) -> None:
    make_task(seeded, "a")
    with seeded._connection:
        seeded._connection.execute("UPDATE tasks SET task_key = '' WHERE id = 'a'")
        seeded._connection.execute(
            "INSERT INTO runs (id, task_id, project_id, role_id, workflow_step, agent_backend, created_at) "
            "VALUES ('r1', 'a', 'p1', 'dev', 'merge', 'claude', %s)",
            (NOW,),
        )
        seeded._connection.execute(
            "INSERT INTO events (id, run_id, task_id, project_id, event_type, timestamp, payload_json) "
            "VALUES ('e1', 'r1', 'a', 'p1', 'engine.merge', %s, %s)",
            (NOW, '{"sha": "abc", "target_before": "def"}'),
        )
    assert seeded._connection.execute("SELECT COUNT(*) FROM task_merges").fetchone()[0] == 0
    seeded._backfill_task_keys()
    rows = seeded._connection.execute("SELECT task_key, sha, target_before FROM task_merges").fetchall()
    assert [tuple(r) for r in rows] == [("FOR-2", "abc", "def")]


# --- concurrent writers ---


def test_two_connections_allocate_keys_without_gaps_or_duplicates(store: ForemanStore, database: str) -> None:
    make_project(store)
    make_sprint(store)
    errors: list[BaseException] = []
    per_writer = 12
    both_ready = threading.Barrier(2)

    def write(tag: str) -> None:
        # Each writer has a connection of its own, made in its own thread.
        try:
            with ForemanStore(database) as connection:
                both_ready.wait(timeout=30)
                for n in range(per_writer):
                    make_task(connection, f"{tag}{n}")
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=write, args=("a",)), threading.Thread(target=write, args=("b",))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    keys = [t.task_key for t in store.list_tasks(project_id="p1")]
    assert len(keys) == 2 * per_writer
    assert sorted(int(k.split("-")[1]) for k in keys) == list(range(1, 2 * per_writer + 1))


def test_a_rolled_back_allocation_leaves_no_gap(store: ForemanStore) -> None:
    make_project(store)
    make_sprint(store)
    make_task(store, "a")
    with pytest.raises(RuntimeError):
        with store.atomic():
            make_task(store, "b")
            raise RuntimeError("stop")
    assert make_task(store, "c").task_key == "FOR-2"



def test_ids_sort_by_their_bytes_on_both_engines(seeded: ForemanStore) -> None:
    # Ties in a list are broken by id; Postgres must not sort them by a locale's rules.
    for task_id in ("ab", "a_c", "B", "a-b"):
        make_task(seeded, task_id)
    assert [t.id for t in seeded.list_tasks()] == ["B", "a-b", "a_c", "ab"]
