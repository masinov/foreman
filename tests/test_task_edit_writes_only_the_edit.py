"""An edit writes only what it changes, never a status the engine set meanwhile (FOR-F260).

An edit is allowed while a step runs, so it does not take the task's hold.
What another writer changed since the caller read the task stays, whether it
was written before the edit began or between the edit's checks and its write.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path

import pytest

from foreman.domain.models import Project, Sprint, Task
from foreman.domain.rests_on import DocumentRef
from foreman.domain.workflow_instances import CHOSEN_BY_PROJECT, WorkflowInstance
from foreman.mutations import MutationError, Mutations
from foreman.mutations.tasks import TASK_EDIT_FIELDS
from foreman.repo.git import run_git
from foreman.store import ForemanStore

NEW_VALUES = {
    "title": "New title",
    "task_type": "fix",
    "acceptance_criteria": "- New",
    "rests_on": ["a.md", "b.md"],
    "labels": ["ui"],
    "description": "New description",
    "priority": 7,
    "depends_on_task_ids": ["other"],
    "executor_overrides": {"policy": {"merge_approval": "human"}},
    "workflow": "development_secure",
}
#: The attribute each edit changes, where its name is another.
ATTRIBUTE = {"workflow": "named_workflow"}


def _commit(repo: Path, text: str) -> str:
    for name in ("a.md", "b.md"):
        (repo / name).write_text(text)
    run_git(repo, "add", ".")
    run_git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", text)
    return run_git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def store(tmp_path: Path, database: str) -> Iterator[ForemanStore]:
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q")
    run_git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    first = _commit(repo, "one")
    with ForemanStore(database) as opened:
        opened.initialize()
        opened.save_project(
            Project(
                id="p1", name="P", repo_path=str(repo), workflow_id="development",
                settings={"labels": {"ui": "the interface"}},
            )
        )
        opened.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        opened.save_task(Task(id="other", sprint_id="s1", project_id="p1", title="Other"))
        opened.save_task(
            Task(
                id="t1", sprint_id="s1", project_id="p1", title="Old title",
                rests_on=[DocumentRef("a.md", "", first)],
            )
        )
        yield opened


@pytest.fixture
def person(store: ForemanStore) -> Mutations:
    return Mutations(store, via="cli", actor="alice")


def _task(store: ForemanStore) -> Task:
    task = store.get_task("t1")
    assert task is not None
    return task


def _engine_moves_it(store: ForemanStore, status: str = "in_progress") -> Task:
    """What an engine writes of a task it runs; returns the row as it left it."""

    task = _task(store)
    task.status = status  # type: ignore[assignment]
    task.branch_name = "feat/t1"
    task.worktree_path = "/trees/t1"
    task.assigned_role = "developer"
    task.workflow_carried_output = "The review's findings."
    task.step_visit_counts = {"develop": 2}
    task.step_visit_numbers = {"develop": 3}
    task.started_at = "2026-12-23T01:00:00Z"
    assert store.update_task_engine_state(task) is True
    return _task(store)


def _before_the_write(person: Mutations, monkeypatch: pytest.MonkeyPatch, act) -> None:
    """Run ``act`` after the edit is checked and before its transaction."""

    write = person._write_edit

    def act_first(*args):
        act()
        return write(*args)

    monkeypatch.setattr(person, "_write_edit", act_first)


def _differ(one: Task, other: Task) -> set[str]:
    return {
        field.name
        for field in fields(Task)
        if getattr(one, field.name) != getattr(other, field.name)
    }


def _edited_events(store: ForemanStore) -> list[dict]:
    return [
        event.payload["changed_fields"]
        for event in store.list_events(task_id="t1")
        if event.event_type == "human.task_edited"
    ]


def test_an_edit_from_an_older_copy_keeps_the_status_the_engine_set(store, person) -> None:
    seen = _task(store)
    engine = _engine_moves_it(store)

    assert person.edit_task(seen, {"title": "New"}) == {"title": "New"}

    after = _task(store)
    assert after.status == "in_progress"
    assert _differ(engine, after) == {"title"}
    # The task runs now, so its next step is told; the caller has the row as it is.
    assert _edited_events(store) == [{"title": "New"}]
    assert _differ(seen, after) == set()


def test_every_edited_field_is_covered() -> None:
    assert set(NEW_VALUES) == set(TASK_EDIT_FIELDS)


@pytest.mark.parametrize("name", TASK_EDIT_FIELDS)
def test_each_field_writes_itself_and_nothing_else(store, person, monkeypatch, name) -> None:
    # What a task waits for changes only before it starts.
    status = "todo" if name == "depends_on_task_ids" else "in_progress"
    left: list[Task] = []
    _before_the_write(person, monkeypatch, lambda: left.append(_engine_moves_it(store, status)))

    changed = person.edit_task(_task(store), {name: NEW_VALUES[name]})

    assert set(changed) == {name}
    assert _differ(left[0], _task(store)) == {ATTRIBUTE.get(name, name)}


def test_a_restamp_keeps_what_the_engine_wrote(store, person, monkeypatch) -> None:
    second = _commit(Path(store.get_project("p1").repo_path), "two")
    left: list[Task] = []
    _before_the_write(person, monkeypatch, lambda: left.append(_engine_moves_it(store)))

    changed = person.restamp_document(_task(store), "a.md")

    after = _task(store)
    assert after.status == "in_progress"
    assert _differ(left[0], after) == {"rests_on"}
    assert [ref.commit for ref in after.rests_on] == [second]
    assert _edited_events(store) == [changed]


def test_a_restamp_from_an_older_copy_keeps_both_other_writers(store, person) -> None:
    _commit(Path(store.get_project("p1").repo_path), "two")
    seen = _task(store)
    _engine_moves_it(store)
    person.edit_task(_task(store), {"rests_on": ["a.md", "b.md"]})

    person.restamp_document(seen, "a.md")

    after = _task(store)
    assert after.status == "in_progress"
    assert [ref.path for ref in after.rests_on] == ["a.md", "b.md"]


def test_documents_changed_while_a_restamp_reads_git_are_not_put_back(store, person, monkeypatch) -> None:
    _commit(Path(store.get_project("p1").repo_path), "two")
    other = Mutations(store, via="cli", actor="bob")
    _before_the_write(person, monkeypatch, lambda: other.edit_task(_task(store), {"rests_on": []}))

    with pytest.raises(MutationError, match="were changed meanwhile"):
        person.restamp_document(_task(store), "a.md")

    assert _task(store).rests_on == []


def test_an_older_copy_does_not_undo_another_persons_edit(store, person) -> None:
    seen = _task(store)
    person.edit_task(_task(store), {"description": "Bob's words", "priority": 3})

    person.edit_task(seen, {"title": "New"})

    after = _task(store)
    assert (after.title, after.description, after.priority) == ("New", "Bob's words", 3)


def test_a_cancelled_task_stays_cancelled_and_a_deleted_one_stays_gone(store, person) -> None:
    seen = _task(store)
    person.cancel_task(_task(store))
    person.edit_task(seen, {"title": "New"})
    assert (_task(store).status, _task(store).title) == ("cancelled", "New")

    other = store.get_task("other")
    person.delete_task(store.get_task("other"))
    with pytest.raises(MutationError, match="is gone"):
        person.edit_task(other, {"title": "New"})
    assert store.get_task("other") is None


def _starts(store: ForemanStore) -> None:
    """The task's first step starts: it is in progress, and its workflow is pinned."""

    _engine_moves_it(store)
    store.start_workflow_instance(
        WorkflowInstance(
            id="wi-1", owner_kind="task", owner_id="t1", project_id="p1",
            workflow_id="development", definition_text="", definition_digest="0" * 64,
            chosen_by=CHOSEN_BY_PROJECT, started_at="2026-12-23T01:00:00Z",
        )
    )


@pytest.mark.parametrize(
    ("name", "words"),
    [("depends_on_task_ids", "only change before it starts"), ("workflow", "has started")],
)
def test_a_task_started_meanwhile_refuses_what_only_a_waiting_one_may_change(
    store, person, monkeypatch, name, words
) -> None:
    _before_the_write(person, monkeypatch, lambda: _starts(store))
    seen = _task(store)

    with pytest.raises(MutationError, match=words):
        person.edit_task(seen, {"title": "New", name: NEW_VALUES[name]})

    # Refused whole: nothing written, and the caller's task is as it was.
    assert (_task(store).title, seen.title, seen.status) == ("Old title", "Old title", "todo")


def test_an_edit_that_changes_nothing_writes_nothing(store, person) -> None:
    engine = _engine_moves_it(store)

    assert person.edit_task(_task(store), {"title": "Old title", "labels": []}) == {}

    assert _differ(engine, _task(store)) == set()
    assert _edited_events(store) == []
