"""A person's unblock, delete and other changes of a task take its hold (FOR-F185, FOR-F247, FOR-F250).

As ``test_person_change_takes_the_hold.py`` for done, cancel, block and
reopen: a task an engine takes, or another person changes, between the read
and the write is refused and left as the other writer has it. Here: unblock
(also where it leaves the task blocked), delete, accepting a change to frozen
files, answering a question, accepting and declining filed work, unplanning,
and deleting a sprint.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from foreman.definitions.question import QUESTION_KIND
from foreman.domain.blocks import Block
from foreman.domain.frozen import Frozen, FrozenPin
from foreman.domain.models import Event, Run, Task, utc_now_text
from foreman.domain.outcome_numbers import STEP_STARTED
from foreman.history.capped import PastCap
from foreman.history.step_start import VIOLATION_EVENT, StartAccount
from foreman.mutations import MutationError
from foreman.store import ForemanStore
from test_change_under_one_hold import _row, _with_step_start
from test_override_does_what_it_names import _git, _mias_task, _repo_with_change
from test_person_change_takes_the_hold import _take, _worker_step
from test_task_responsible import _as

REFUSED = "taken or changed since it was read"


def _accept_frozen(people, task: Task):
    repo = people.store.get_project(task.project_id).repo_path
    return people.accept_frozen(task, expected_head=_git(Path(repo), "rev-parse", "feat/mias"))


#: What each change is called, the status it is made from, and the change.
CHANGES: dict[str, tuple[str, Callable]] = {
    "unblock": ("blocked", lambda people, task: people.unblock_task(task)),
    "delete": ("todo", lambda people, task: people.delete_task(task)),
    "delete sprint": (
        "todo",
        lambda people, task: people.delete_sprint(people.store.get_sprint(task.sprint_id)),
    ),
    "accept frozen": ("blocked", _accept_frozen),
    "answer": ("blocked", lambda people, task: people.answer_question(task, option=1)),
    "accept": ("triage", lambda people, task: people.accept_task(task)),
    "decline": ("triage", lambda people, task: people.decline_task(task, "Not now.")),
    "unplan": ("todo", lambda people, task: people.unplan_task(task)),
}

each_change = pytest.mark.parametrize("name", list(CHANGES))


def _stored(store: ForemanStore, tmp_path: Path, name: str):
    """Olga, Mia, and Mia's task as the change ``name`` is made from it."""

    repo = _repo_with_change(tmp_path, "feat/mias")
    project, olga, mia, task = _mias_task(store, repo)
    task.status = CHANGES[name][0]
    if task.status == "blocked":
        task.blocked_reason = "Wait."
        task.block = Block(kind="question" if name == "answer" else "person", step="review")
    store.save_task(task)
    if name == "accept frozen":
        base = _git(repo, "rev-parse", "main")
        pin = FrozenPin(blob=_git(repo, "rev-parse", "main:app.py"), base=base, mode="100644")
        frozen = Frozen(files=("app.py",), commit=base, step="plan", pins={"app.py": pin})
        assert store.replace_frozen(task.id, expected=store.frozen_record(task.id), frozen=frozen)
    if name == "answer":
        question = {
            "question": "Which one?",
            "options": ["This", "That"],
            "recommendation": {"option": 1, "why": "It is shorter."},
        }
        store.save_run(
            Run(
                id="run-asked", task_id=task.id, project_id=project.id, role_id="developer",
                workflow_step="review", agent_backend="claude_code", status="completed", outcome="ask",
                created_at=utc_now_text(), record={"kind": QUESTION_KIND, "fields": question},
            )
        )
    return olga, mia, store.get_task(task.id)


def _before_the_write(people, act: Callable[[], None]) -> list[bool]:
    """Run ``act`` once, as late as another connection can write before the change does.

    That is after the check that no step is running, when it is made outside a
    transaction, or else just before the change's transaction begins (inside
    it, the writers' lock makes another writer wait).
    """

    done: list[bool] = []
    refuse, transaction = people._refuse_if_running, people._one_transaction

    def once() -> None:
        if not done and not people.store._connection._atomic:
            done.append(True)
            act()

    def checked(*args):
        refuse(*args)
        once()

    def begin():
        once()
        return transaction()

    people._refuse_if_running = checked
    people._one_transaction = begin
    return done


@each_change
def test_a_task_an_engine_takes_before_the_write_is_left_as_the_engine_has_it(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    _, mia, task = _stored(store, tmp_path, name)
    people = _as(store, mia)
    events = len(store.list_events(task_id=task.id))
    taken: dict = {}

    with ForemanStore(store.location) as engine:

        def engine_takes() -> None:
            _take(engine, task)
            taken.update(_row(engine, task.id))

        done = _before_the_write(people, engine_takes)
        with pytest.raises(MutationError, match=REFUSED):
            CHANGES[name][1](people, task)
        assert done and _row(engine, task.id) == taken
    assert len(store.list_events(task_id=task.id)) == events


@pytest.mark.parametrize("name", [name for name in CHANGES if name != "delete sprint"])
def test_a_task_another_person_changes_before_the_write_is_left_as_they_left_it(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    olga, mia, task = _stored(store, tmp_path, name)
    people = _as(store, mia)
    left: dict = {}

    with ForemanStore(store.location) as other:

        def olga_cancels() -> None:
            _as(other, olga).cancel_task(other.get_task(task.id))
            left.update(_row(other, task.id))

        done = _before_the_write(people, olga_cancels)
        with pytest.raises(MutationError, match=REFUSED):
            CHANGES[name][1](people, task)
        assert done and _row(other, task.id) == left
    assert left["status"] == "cancelled"


@each_change
def test_a_step_a_worker_still_runs_refuses_the_change(store: ForemanStore, tmp_path: Path, name: str) -> None:
    _, mia, task = _stored(store, tmp_path, name)
    _worker_step(store, task, taken=True)
    before = _row(store, task.id)

    with pytest.raises(MutationError, match="still running on the worker box"):
        CHANGES[name][1](_as(store, mia), task)
    assert _row(store, task.id) == before


@each_change
def test_a_task_nobody_else_touched_is_changed_and_the_hold_given_back(
    store: ForemanStore, tmp_path: Path, name: str
) -> None:
    _, mia, task = _stored(store, tmp_path, name)

    CHANGES[name][1](_as(store, mia), task)
    after = store.get_task(task.id)
    expected = {
        "unblock": "todo", "delete": None, "delete sprint": None, "accept frozen": "blocked",
        "answer": "in_progress", "accept": "todo", "decline": "declined", "unplan": "todo",
    }
    assert (after.status if after else None) == expected[name]
    assert store.get_active_lease(project_id=task.project_id, resource_type="task", resource_id=task.id) is None


# --- Unblock, where it leaves the task blocked ---------------------------------------


@pytest.mark.parametrize("leaves", ["what the checks found", "its route unread"])
def test_an_unblock_that_leaves_the_task_blocked_is_written_under_the_hold(
    store: ForemanStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leaves: str
) -> None:
    olga, mia, task = _stored(store, tmp_path, "unblock")
    people = _as(store, mia)
    if leaves == "what the checks found":
        task = _with_step_start(store, tmp_path / "alpha", task)
        monkeypatch.setattr(
            people, "_check_step_start", lambda task: StartAccount(reason="It wrote outside its scope.")
        )
    else:
        task.block = Block(kind="route_unreadable", step="review", route={"trigger": "completion:done"})
        store.save_task(task)
        monkeypatch.setattr(people, "_resume_at_route", lambda *args: ("git still fails.", None, None))
    left: dict = {}

    with ForemanStore(store.location) as other:

        def olga_cancels() -> None:
            _as(other, olga).cancel_task(other.get_task(task.id))
            left.update(_row(other, task.id))

        # The old write was in no transaction: caught at its save.
        save = store.save_task

        def save_task(saved: Task) -> Task:
            if not left:
                olga_cancels()
            return save(saved)

        monkeypatch.setattr(store, "save_task", save_task)
        _before_the_write(people, olga_cancels)
        with pytest.raises(MutationError, match=REFUSED):
            people.unblock_task(store.get_task(task.id))
        assert left and _row(other, task.id) == left


#: Each way an unblock leaves the task blocked, and what it adds to the reason.
LEFT_BLOCKED = {
    "what the checks found": "It wrote outside its scope.",
    "past its cap": "git still fails at the cap.",
    "its route unread": "git still fails.",
}


@pytest.mark.parametrize("leaves", list(LEFT_BLOCKED))
def test_an_unblock_that_leaves_the_task_blocked_keeps_a_scope_set_before_its_write(
    store: ForemanStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leaves: str
) -> None:
    """FOR-F290: it writes its reason, never the block it read before its transaction."""

    olga, mia, task = _stored(store, tmp_path, "unblock")
    people = _as(store, mia)
    why = LEFT_BLOCKED[leaves]
    violation = {"step": "review", "role": "code_reviewer", "paths": ["app.py"], "path_count": 1}
    kind, route = "person", None
    if leaves == "what the checks found":
        task = _with_step_start(store, tmp_path / "alpha", task)
        account = StartAccount(reason=why, events=((VIOLATION_EVENT, violation),))
        monkeypatch.setattr(people, "_check_step_start", lambda task: account)
    elif leaves == "past its cap":
        kind = "step_cap"
        monkeypatch.setattr(people, "_still_capped", lambda *args: True)
        monkeypatch.setattr(people, "_past_cap", lambda *args: PastCap(blocked=why))
    else:
        kind, route = "route_unreadable", {"trigger": "completion:done"}
        monkeypatch.setattr(people, "_resume_at_route", lambda *args: (why, None, None))
    task.block = Block(kind=kind, step="review", route=route)
    store.save_task(task)

    with ForemanStore(store.location) as other:
        hers = _as(other, olga)
        hers.actor = olga.name
        done = _before_the_write(people, lambda: hers.set_block_scope(other.get_task(task.id), "project"))
        after = people.unblock_task(store.get_task(task.id))
        assert done
        scoped = other.latest_task_event(task.id, "human.block_scope_changed")
    assert scoped is not None
    assert (after.status, after.blocked_reason) == ("blocked", f"Wait. {why}")
    assert (after.block.kind, after.block.scope) == (kind, "project")
    assert after.block.scope_set_by == olga.name and after.block.scope_set_at
    # What the checks found is still added to the block's record.
    found = after.block.write_scope
    assert (found and found["paths"]) == (["app.py"] if leaves == "what the checks found" else None)


@pytest.mark.parametrize("change", ["mark done", "move"])
def test_a_close_or_move_the_checks_refuse_keeps_a_scope_set_before_its_write(
    store: ForemanStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The block these leave is the stored one too, with what the checks found added."""

    olga, mia, task = _stored(store, tmp_path, "unblock")
    task = _with_step_start(store, tmp_path / "alpha", task)
    people = _as(store, mia)
    why = "It wrote outside its scope."
    monkeypatch.setattr(people, "_check_step_start", lambda task: StartAccount(reason=why))

    with ForemanStore(store.location) as other:
        hers = _as(other, olga)
        hers.actor = olga.name
        done = _before_the_write(people, lambda: hers.set_block_scope(other.get_task(task.id), "project"))
        with pytest.raises(MutationError, match="was blocked, not"):
            if change == "move":
                people.move_task_to_step(task, "develop", reason="Again.")
            else:
                people.complete_task(task, "Done by hand.")
        assert done
    after = store.get_task(task.id)
    assert (after.status, after.blocked_reason) == ("blocked", f"Wait. {why}")
    assert (after.block.kind, after.block.scope) == ("person", "project")
    assert after.block.scope_set_by == olga.name and after.block.scope_set_at


# --- Delete --------------------------------------------------------------------------


def test_a_step_that_starts_before_the_delete_keeps_the_task_its_run_and_its_worktree(
    store: ForemanStore, tmp_path: Path
) -> None:
    """FOR-F250: whatever starts before the delete's transaction is seen by the checks in it."""

    _, mia, task = _stored(store, tmp_path, "delete")
    task.worktree_path = str(tmp_path / "worktree")
    store.save_task(task)
    people = _as(store, mia)
    removed: list[str] = []
    people._remove_worktree = lambda project, recorded: removed.append(recorded)

    with ForemanStore(store.location) as engine:

        def step_runs() -> None:
            # Started, ended and given back: only its record says it ran.
            now = utc_now_text()
            engine.save_run(
                Run(
                    id="run-started", task_id=task.id, project_id=task.project_id, role_id="developer",
                    workflow_step="develop", agent_backend="claude_code", status="completed",
                    created_at=now, completed_at=now,
                )
            )
            engine.save_event(
                Event(
                    id="evt-started", run_id="run-started", task_id=task.id, project_id=task.project_id,
                    event_type=STEP_STARTED, timestamp=now, payload={"step": "develop"},
                )
            )

        _before_the_write(people, step_runs)
        with pytest.raises(MutationError, match="a step has started for it"):
            people.delete_task(task)
    assert removed == []
    assert store.get_task(task.id).worktree_path == task.worktree_path
    assert [run.id for run in store.list_runs(task_id=task.id)] == ["run-started"]


def test_a_delete_removes_the_worktree_once_the_task_is_gone(store: ForemanStore, tmp_path: Path) -> None:
    _, mia, task = _stored(store, tmp_path, "delete")
    task.worktree_path = str(tmp_path / "worktree")
    store.save_task(task)
    people = _as(store, mia)
    gone_when_removed: list[bool] = []
    people._remove_worktree = lambda project, recorded: gone_when_removed.append(
        store.get_task(task.id) is None
    )

    removal = people.delete_task(task)
    assert gone_when_removed == [True]
    assert removal.removed_worktree == str(tmp_path / "worktree")


# --- A task planned meanwhile --------------------------------------------------------


def test_a_task_planned_since_it_was_read_is_not_declined(store: ForemanStore, tmp_path: Path) -> None:
    """Planning keeps the status and makes no move: the decline reads where the task is under its hold."""

    olga, mia, planned = _stored(store, tmp_path, "unplan")
    hers = _as(store, olga)
    sprint = store.get_sprint(planned.sprint_id)
    task = store.get_task(hers.unplan_task(planned).id)
    hers.plan_tasks([store.get_task(task.id)], sprint=sprint)

    with pytest.raises(MutationError, match="already planned into sprint"):
        _as(store, mia).decline_task(task)
    after = store.get_task(task.id)
    assert (after.status, after.sprint_id) == ("todo", sprint.id)
