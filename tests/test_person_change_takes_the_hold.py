"""A person's done, cancel, block and reopen take the task's hold, and the hold sees a worker's step (FOR-F198).

- Each of the four is written under ``LeaseStore.hold_task_for_change``, as a
  move is: a task an engine takes, or another person changes, between the read
  and the write is refused, and its row is as the other writer left it.
- The hold reads ``worker_steps``: a step a worker is still running, though
  the engine that sent it is gone, refuses the change. One no worker took, or
  whose worker stopped renewing, is withdrawn with the change, so that what
  a dead engine left never keeps a person from their task.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from foreman.domain.models import Run, Task, utc_now_text
from foreman.domain.workers import WorkerStep
from foreman.history.blocks import block_of
from foreman.mutations import MutationError
from foreman.mutations.workers import WorkerRefused, acquire_step, add_worker, renew_step
from foreman.store import ForemanStore
from test_change_under_one_hold import _row, _with_step_start
from test_override_does_what_it_names import _mias_task, _repo_with_change
from test_task_responsible import _as

#: What each change is called, the status it is made from, and the change.
CHANGES = {
    "done": ("todo", lambda people, task: people.complete_task(task, "Finished elsewhere.")),
    "cancel": ("todo", lambda people, task: people.cancel_task(task)),
    "block": ("todo", lambda people, task: people.block_task(task, "Wait for the owner.")),
    "reopen": ("cancelled", lambda people, task: people.reopen_task(task)),
}
EVENTS = {
    "done": "human.task_completed",
    "cancel": "human.task_cancelled",
    "block": "human.task_blocked",
    "reopen": "human.task_reopened",
}
AFTER = {"done": "done", "cancel": "cancelled", "block": "blocked", "reopen": "todo"}

each_change = pytest.mark.parametrize("name", list(CHANGES))


def _stored(store: ForemanStore, tmp_path: Path, status: str, *, started: bool = False):
    """Olga, Mia, and Mia's task at ``status``; ``started`` leaves it a stored step start."""

    repo = _repo_with_change(tmp_path, "feat/mias")
    _, olga, mia, task = _mias_task(store, repo)
    task.status = status
    store.save_task(task)
    if started:
        _with_step_start(store, repo, task)
    return olga, mia, store.get_task(task.id)


def _once_read(people, act, *, at: str = "_subject") -> None:
    """Run ``act`` once the change has read and checked the task, before it writes.

    ``_subject`` reads git for the change's move: after the checks, before the
    transaction. A Block that waits for a step makes no move yet; it is
    caught where its transaction begins.
    """

    original = getattr(people, at)
    done: list[bool] = []

    def act_first(*args):
        if not done:
            done.append(True)
            act()
        return original(*args)

    setattr(people, at, act_first)


def _take(store: ForemanStore, task: Task) -> None:
    assert store.acquire_lease(
        project_id=task.project_id, resource_type="task", resource_id=task.id,
        holder_id="engine-1", lease_token="token-1",
    ) is not None


def _worker_step(store: ForemanStore, task: Task, *, taken: bool, lease_seconds: float = 180.0):
    """A step an engine sent to a worker before it died; the worker's hold on it when ``taken``."""

    step = store.queue_worker_step(
        WorkerStep(
            id="wstep-left", project_id=task.project_id, task_id=task.id, backend="claude_code",
            config={"prompt": "Do it."}, created_at=utc_now_text(),
        )
    )
    worker = add_worker(store, name="box", actor="ada").worker
    return worker, (acquire_step(store, worker, step.id, lease_seconds=lease_seconds) if taken else None)


# --- Each change is written under the hold -------------------------------------------


@each_change
@pytest.mark.parametrize("started", [False, True])
def test_a_task_an_engine_takes_before_the_write_is_left_as_the_engine_has_it(
    store: ForemanStore, tmp_path: Path, name: str, started: bool
) -> None:
    status, change = CHANGES[name]
    _, mia, task = _stored(store, tmp_path, status, started=started)
    people = _as(store, mia)
    taken: dict = {}

    with ForemanStore(store.location) as engine:

        def engine_takes() -> None:
            _take(engine, task)
            taken.update(_row(engine, task.id))

        _once_read(people, engine_takes)
        with pytest.raises(MutationError, match="taken or changed since it was read"):
            change(people, task)
        assert taken and _row(engine, task.id) == taken
    assert store.latest_task_event(task.id, EVENTS[name]) is None


@each_change
def test_a_task_another_person_changes_before_the_write_is_left_as_they_left_it(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    status, change = CHANGES[name]
    olga, mia, task = _stored(store, tmp_path, status)
    people = _as(store, mia)
    left: dict = {}

    with ForemanStore(store.location) as other:

        def olga_changes() -> None:
            hers = _as(other, olga)
            if status == "cancelled":
                hers.reopen_task(other.get_task(task.id))
            hers.block_task(other.get_task(task.id), "Hold on, I am looking at it.")
            left.update(_row(other, task.id))

        _once_read(people, olga_changes)
        with pytest.raises(MutationError, match=f"is blocked now, not {status}"):
            change(people, task)
        assert _row(other, task.id) == left
    assert store.get_task(task.id).blocked_reason == "Hold on, I am looking at it."


@each_change
def test_a_task_changed_since_the_caller_read_it_is_refused(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    status, change = CHANGES[name]
    olga, mia, task = _stored(store, tmp_path, status)
    hers = _as(store, olga)
    if status == "cancelled":
        hers.reopen_task(store.get_task(task.id))
    hers.block_task(store.get_task(task.id), "Hold on, I am looking at it.")

    with pytest.raises(MutationError, match=f"is blocked now, not {status}"):
        change(_as(store, mia), task)
    assert store.get_task(task.id).blocked_reason == "Hold on, I am looking at it."


@each_change
def test_an_edit_made_since_the_caller_read_the_task_is_kept(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    status, change = CHANGES[name]
    _, mia, task = _stored(store, tmp_path, status)
    edited = store.get_task(task.id)
    edited.title = "Edited meanwhile"
    store.save_task(edited)

    change(_as(store, mia), task)
    after = store.get_task(task.id)
    assert (after.title, after.status) == ("Edited meanwhile", AFTER[name])


@each_change
def test_a_task_nobody_else_touched_is_changed_and_the_hold_given_back(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    status, change = CHANGES[name]
    _, mia, task = _stored(store, tmp_path, status, started=True)

    change(_as(store, mia), task)
    after = store.get_task(task.id)
    assert (after.status, after.step_start_step) == (AFTER[name], None)
    assert store.latest_task_event(task.id, EVENTS[name]) is not None
    assert store.get_active_lease(project_id=task.project_id, resource_type="task", resource_id=task.id) is None


def test_a_refused_cancel_leaves_the_worktree_and_a_cancel_removes_it(
    store: ForemanStore, tmp_path: Path
) -> None:
    _, mia, task = _stored(store, tmp_path, "todo")
    task.worktree_path = str(tmp_path / "worktree")
    store.save_task(task)
    people = _as(store, mia)
    removed: list[str] = []
    people._remove_worktree = lambda project, recorded: removed.append(recorded)
    _once_read(people, lambda: _take(store, task))

    with pytest.raises(MutationError, match="taken or changed since it was read"):
        people.cancel_task(task)
    assert removed == []
    assert store.get_task(task.id).worktree_path == str(tmp_path / "worktree")

    store.expire_resource_leases(
        project_id=task.project_id, resource_type="task", resource_id=task.id, force=True
    )
    removal = people.cancel_task(store.get_task(task.id))
    assert removed == [str(tmp_path / "worktree")] == [removal.removed_worktree]
    after = store.get_task(task.id)
    assert (after.status, after.worktree_path) == ("cancelled", None)


def test_a_block_asked_for_while_the_engine_finishes_the_task_is_refused(
    store: ForemanStore, tmp_path: Path
) -> None:
    _, mia, task = _stored(store, tmp_path, "in_progress")
    _take(store, task)
    people = _as(store, mia)

    def engine_finishes() -> None:
        current = store.get_task(task.id)
        current.status = "done"
        store.save_task(current)

    _once_read(people, engine_finishes, at="_one_transaction")
    with pytest.raises(MutationError, match="is done now, not in_progress"):
        people.block_task(task, "Wait.")
    after = store.get_task(task.id)
    # A Block left waiting here would be applied to the finished task.
    assert (after.status, after.block_requested) == ("done", None)


# --- The hold sees a worker's step ---------------------------------------------------


def _move(people, task):
    return people.move_task_to_step(task, "develop", reason="Again.")


@pytest.mark.parametrize("name", [*CHANGES, "move"])
def test_a_step_a_worker_still_runs_for_an_engine_that_died_refuses_the_change(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    status, change = CHANGES.get(name, ("blocked", _move))
    _, mia, task = _stored(store, tmp_path, status)
    _worker_step(store, task, taken=True)
    if name == "move":
        # Reading a block with no record writes the record it had.
        block_of(store, task)
    before = _row(store, task.id)

    with pytest.raises(MutationError, match="still running on the worker box"):
        change(_as(store, mia), task)
    assert _row(store, task.id) == before
    assert store.get_worker_step("wstep-left").state == "running"


@pytest.mark.parametrize("name", [*CHANGES, "move"])
def test_a_step_no_worker_took_is_withdrawn_with_the_change(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    status, change = CHANGES.get(name, ("blocked", _move))
    _, mia, task = _stored(store, tmp_path, status)
    worker, _ = _worker_step(store, task, taken=False)

    change(_as(store, mia), task)
    left = store.get_worker_step("wstep-left")
    assert (left.state, left.config) == ("cancelled", {})
    with pytest.raises(WorkerRefused):
        acquire_step(store, worker, left.id)


def test_a_refused_change_leaves_the_waiting_step_waiting(store: ForemanStore, tmp_path: Path) -> None:
    _, mia, task = _stored(store, tmp_path, "todo")
    _worker_step(store, task, taken=False)
    people = _as(store, mia)
    _once_read(people, lambda: _take(store, task))

    with pytest.raises(MutationError):
        people.cancel_task(task)
    assert store.get_worker_step("wstep-left").state == "queued"


def test_a_step_whose_worker_stopped_renewing_does_not_keep_a_person_from_the_task(
    store: ForemanStore, tmp_path: Path
) -> None:
    _, mia, task = _stored(store, tmp_path, "in_progress")
    _, held = _worker_step(store, task, taken=True, lease_seconds=-60.0)

    _as(store, mia).cancel_task(task)
    assert store.get_task(task.id).status == "cancelled"
    # A worker that comes back is told to stop the step.
    assert renew_step(store, held.step, held.step.fencing) is True


def test_a_block_waits_for_the_step_a_worker_still_runs(store: ForemanStore, tmp_path: Path) -> None:
    _, mia, task = _stored(store, tmp_path, "in_progress")
    _worker_step(store, task, taken=True)

    waiting = _as(store, mia).block_task(task, "Wait for the owner.")
    assert (waiting.status, waiting.block_requested) == ("in_progress", "Wait for the owner.")


def test_a_run_a_dead_engine_left_running_does_not_keep_a_person_from_the_task(
    store: ForemanStore, tmp_path: Path
) -> None:
    _, mia, task = _stored(store, tmp_path, "in_progress")
    store.save_run(
        Run(
            id="run-left", task_id=task.id, project_id=task.project_id, role_id="developer",
            workflow_step="develop", agent_backend="claude_code", status="running", created_at=utc_now_text(),
        )
    )
    _as(store, mia).complete_task(task, "Finished elsewhere.")
    assert store.get_task(task.id).status == "done"
