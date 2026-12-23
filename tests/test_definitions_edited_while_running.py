"""A role or workflow edited while the engine's pass runs is used from the next step or task (FOR-F263).

Editing a role or a workflow does not change the project's row, so the engine
compares the definitions themselves before each step and before it chooses a
task. Each test edits them through a store of its own, as ``foreman role set``
and ``foreman workflow set`` do, while a task's develop step runs.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from foreman.definitions.layers import remove_definition, save_role, save_workflow
from foreman.definitions.roles import default_roles_dir, load_role_text, role_digest
from foreman.domain.models import Task, utc_now_text
from foreman.domain.resources import MERGE_RESOURCE, merge_resource_id
from foreman.engine.errors import TaskExecutionError
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.runner.base import AgentRunConfig
from foreman.store import ForemanStore

from test_parallel_tasks import _WORKFLOW, _HeldRunner, _in_background, _runs, _seed, _until

#: Develop, then develop again by another role, then the rest: a second agent step.
_POLISHED = (
    _WORKFLOW.format(needs="")
    .replace(
        '[[steps]]\nid = "test"',
        '[[steps]]\nid = "polish"\nrole = "polisher"\n\n[[steps]]\nid = "test"',
        1,
    )
    .replace(
        'trigger = "completion:done"\nto = "test"',
        'trigger = "completion:done"\nto = "polish"\n\n'
        '[[transitions]]\nfrom = "polish"\ntrigger = "completion:done"\nto = "test"',
        1,
    )
)


class _Runner(_HeldRunner):
    """The held runner, noting the model each step of a task was run with."""

    def __init__(self) -> None:
        super().__init__()
        self.models: dict[str, list[str | None]] = {}

    def run(self, config: AgentRunConfig):
        title = config.prompt.split("## Task: ", 1)[1].splitlines()[0].strip()
        self.models.setdefault(title, []).append(config.model)
        # Every step commits something of its own.
        (Path(config.working_dir) / f"{title} {len(self.models[title])}.txt").write_text("x\n")
        yield from super().run(config)


def _role(role_id: str = "developer", model: str = "") -> str:
    text = (default_roles_dir() / "developer.toml").read_text(encoding="utf-8")
    return text.replace('id = "developer"', f'id = "{role_id}"', 1).replace(
        'model = ""', f'model = "{model}"', 1
    )


def _workflow(workflow_id: str = "development", *, extra: str = "") -> str:
    return _WORKFLOW.format(needs=extra).replace('id = "development"', f'id = "{workflow_id}"', 1)


def _write_unchecked(store: ForemanStore, kind: str, definition_id: str, body: str) -> None:
    """Store a definition past the checks a save makes."""

    store.add_definition_revision(
        project_id="p",
        kind=kind,
        definition_id=definition_id,
        body=body,
        removed=False,
        changed_by="tests",
        changed_at=utc_now_text(),
    )


class _Pass:
    """A pass in the background, with the project's own definitions."""

    def __init__(self, database: str, titles: list[str]) -> None:
        self.database = database
        self.titles = titles
        self.runner = _Runner()
        self.store = ForemanStore(database)
        self.engine = ForemanOrchestrator(self.store, agent_runners={"claude_code": self.runner})
        self.engine.place_tick_seconds = 0.05
        self.engine.place_fill_seconds = 0.1
        self.thread, self.outcome = _in_background(self.engine.run_project, "p")

    @contextmanager
    def person(self) -> Iterator[ForemanStore]:
        with ForemanStore(self.database) as store:
            yield store

    def let_end(self, title: str, task_id: str) -> None:
        """Let one task run to its end before any other is let go.

        Two let go together may reach the merge together: the second then
        gives its place back to wait for it, and a held project starts nothing.
        """

        self.runner.release(title)
        with self.person() as person:
            _until(lambda: person.get_task(task_id).status == "done" or not self.thread.is_alive())

    def finish(self) -> None:
        for title in self.titles:
            self.runner.release(title)
        self.thread.join(timeout=120)
        assert not self.thread.is_alive()

    def close(self) -> None:
        self.engine.close()
        self.store.close()


@contextmanager
def _running(
    database: str, tmp_path: Path, titles: list[str], *, places: int, workflow: str | None = None
) -> Iterator[_Pass]:
    """The pass, with Task A's develop step under way; every step is let go at the end."""

    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, titles, parallel_tasks=places)
        save_role(seed, "p", _role("polisher"), changed_by="tests")
        save_workflow(seed, "p", workflow or _workflow(), changed_by="tests")
    running = _Pass(database, titles)
    try:
        try:
            running.runner.started("Task A")
            yield running
        finally:
            running.finish()
    finally:
        running.close()


@pytest.mark.parametrize("places", [1, 2])
@pytest.mark.parametrize("scope", ["p", None])
def test_an_edited_role_is_used_by_the_next_step_and_the_next_task(
    database: str, tmp_path: Path, places: int, scope: str | None
) -> None:
    titles = ["Task A", "Task B", "Task C"]
    with _running(database, tmp_path, titles, places=places, workflow=_POLISHED) as running:
        with running.person() as person:
            if scope is None:
                save_role(person, None, _role("developer", "model-new"), changed_by="tests")
            else:
                save_role(person, "p", _role("developer", "model-new"), changed_by="tests")
            save_role(person, "p", _role("polisher", "polish-new"), changed_by="tests")
        running.finish()
        assert "error" not in running.outcome, running.outcome
        # The step under way keeps its role; the task's next step has the new one.
        assert running.runner.models["Task A"] == [None, "polish-new"]
        assert running.runner.models["Task C"] == ["model-new", "polish-new"]
        [polished] = _runs(running.store, "tA", "polish")
        assert polished.role_digest == role_digest(
            load_role_text(_role("polisher", "polish-new"), "polisher")
        )


@pytest.mark.parametrize("places", [1, 2])
def test_an_edited_workflow_is_the_next_tasks_and_a_task_under_way_keeps_its_own(
    database: str, tmp_path: Path, places: int
) -> None:
    titles = ["Task A", "Task B", "Task C"]
    with _running(database, tmp_path, titles, places=places) as running:
        with running.person() as person:
            save_workflow(person, "p", _POLISHED, changed_by="tests")
        running.finish()
        assert "error" not in running.outcome, running.outcome
        assert _runs(running.store, "tA", "polish") == []
        assert len(_runs(running.store, "tC", "polish")) == 1
        assert [running.store.get_task(t).status for t in ("tA", "tC")] == ["done", "done"]


@pytest.mark.parametrize("places", [1, 2])
def test_a_task_that_names_a_workflow_made_during_the_pass_runs_through_it(
    database: str, tmp_path: Path, places: int
) -> None:
    with _running(database, tmp_path, ["Task A"], places=places) as running:
        running.titles.append("Task N")
        with running.person() as person:
            save_workflow(person, "p", _workflow("made_now"), changed_by="tests")
            person.save_task(
                Task(
                    id="tN",
                    sprint_id="s",
                    project_id="p",
                    title="Task N",
                    status="todo",
                    task_key="P-N",
                    named_workflow="made_now",
                    acceptance_criteria=person.get_task("tA").acceptance_criteria,
                    order_index=9,
                )
            )
        running.finish()
        assert "error" not in running.outcome, running.outcome
        task = running.store.get_task("tN")
        assert (task.status, task.blocked_reason) == ("done", None)
        assert running.store.workflow_instance("task", "tN").workflow_id == "made_now"


@pytest.mark.parametrize("places", [1, 2])
def test_definitions_that_do_not_load_start_no_task_and_let_the_running_one_end(
    database: str, tmp_path: Path, places: int
) -> None:
    """Written past the checks of a save: the task under way goes on with the ones it has."""

    titles = ["Task A", "Task B", "Task C"]
    with _running(database, tmp_path, titles, places=places, workflow=_POLISHED) as running:
        if places == 2:
            running.runner.started("Task B")
        with running.person() as person:
            _write_unchecked(person, "role", "stray", "not a role")
        time.sleep(0.5)
        running.let_end("Task A", "tA")
        running.finish()
        result = running.outcome["result"]
        assert result.stop_reason == "unusable_definitions" and "role 'stray'" in result.detail
        assert "tA" in result.executed_task_ids
        assert running.store.get_task("tA").status == "done"
        assert running.store.get_task("tC").status == "todo"
        assert running.store.list_leases(resource_type="task", status="active") == []


@pytest.mark.parametrize("places", [1, 2])
def test_a_workflow_the_project_cannot_run_with_starts_no_task(
    database: str, tmp_path: Path, places: int
) -> None:
    """It loads, and the check of a pass's start refuses it: also when a step loaded it first."""

    titles = ["Task A", "Task B", "Task C"]
    with _running(database, tmp_path, titles, places=places) as running:
        if places == 2:
            running.runner.started("Task B")
        with running.person() as person:
            _write_unchecked(
                person, "workflow", "development", _workflow(extra='needs = ["nowhere"]')
            )
        time.sleep(0.5)
        running.let_end("Task A", "tA")
        running.finish()
        result = running.outcome["result"]
        assert result.stop_reason == "unusable_definitions"
        assert "cannot run for project 'p'" in result.detail
        assert running.store.get_task("tA").status == "done"
        assert running.store.get_task("tC").status == "todo"


@pytest.mark.parametrize("places", [1, 2])
def test_a_task_that_waits_for_the_merge_is_held_and_lands_once_the_definition_is_corrected(
    database: str, tmp_path: Path, places: int
) -> None:
    """It gave its place back to wait, so a held project does not start it again; nothing of it is lost."""

    titles = ["Task A"]
    with _running(database, tmp_path, titles, places=places) as running:
        with running.person() as person:
            assert person.take_resources(
                project_id="p", task_id="hand", step="merge", holder_id="a-person",
                lease_token="h", needs=[MERGE_RESOURCE], plans=[[merge_resource_id("p")]],
            ).ready  # fmt: skip
            _write_unchecked(person, "role", "stray", "not a role")
        running.finish()
        assert running.outcome["result"].stop_reason == "unusable_definitions", running.outcome
        task = running.store.get_task("tA")
        assert (task.status, task.workflow_current_step) == ("in_progress", "merge")
        assert running.store.list_leases(resource_type="task", status="active") == []

        with running.person() as person:
            person.release_resource_leases(task_id="hand", holder_id="a-person", lease_token="h")
        # The merge is free, and the project still held.
        assert running.engine.run_project("p").stop_reason == "unusable_definitions"
        assert running.store.get_task("tA").status == "in_progress"

        with running.person() as person:
            remove_definition(person, "p", "role", "stray", changed_by="a person")
        running.engine.run_project("p")
        task = running.store.get_task("tA")
        assert (task.status, task.blocked_reason) == ("done", None)
        # It went on at its merge: no agent's work was done again.
        assert len(_runs(running.store, "tA", "develop")) == 1


def test_a_role_removed_from_under_a_task_stops_it_at_its_next_step(
    database: str, tmp_path: Path
) -> None:
    """The pinned workflow is loaded with the roles of the moment, within a pass too."""

    with _running(database, tmp_path, ["Task A"], places=1, workflow=_POLISHED) as running:
        with running.person() as person:
            save_workflow(person, "p", _workflow(), changed_by="tests")
            remove_definition(person, "p", "role", "polisher", changed_by="tests")
        running.finish()
        error = running.outcome.get("error")
        assert isinstance(error, TaskExecutionError), running.outcome
        assert "unknown role 'polisher'" in str(error.cause)
        # The step that ran is kept, and the task stands at the next one.
        assert [run.status for run in _runs(running.store, "tA", "develop")] == ["completed"]
        assert running.store.get_task("tA").workflow_current_step == "polish"


def test_an_edit_taken_back_while_a_step_ran_leaves_nothing_behind(
    database: str, tmp_path: Path
) -> None:
    """A step loaded the edit; the pass, which had checked the text before it, loads that again."""

    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, [], parallel_tasks=1)
        save_role(store, "p", _role("developer", "model-old"), changed_by="tests")
        engine = ForemanOrchestrator(store)
        engine._load_workflow_for_project(project)
        save_role(store, "p", _role("developer", "model-new"), changed_by="tests")
        assert engine.refresh_definitions("p")
        assert engine.roles["developer"].agent.model == "model-new"
        save_role(store, "p", _role("developer", "model-old"), changed_by="tests")
        engine._project_now(store.get_project("p"))
        assert engine.roles["developer"].agent.model == "model-old"
        engine.close()


def test_a_sprint_starts_with_the_definitions_of_now(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _seed(store, tmp_path, [], parallel_tasks=1)
        engine = ForemanOrchestrator(store)
        engine.use_project_definitions("p")
        text = _role("developer", "model-new")
        with ForemanStore(database) as person:
            save_role(person, "p", text, changed_by="tests")
        roles, _ = engine.sprints.definitions("p")
        assert roles["developer"].agent.model == "model-new"
        engine.close()
