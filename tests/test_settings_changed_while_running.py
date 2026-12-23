"""What a person changes on a project while the engine's pass runs is used from the next step or task (FOR-F174).

A pass fed with tasks does not end, so the engine reads the project again
before each step and before it chooses a task. Each test changes the project
through a store of its own, as ``foreman config`` does, while a task's
develop step runs.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from foreman.cli import main
from foreman.definitions.layers import save_workflow
from foreman.domain.models import Task
from foreman.engine.errors import OrchestratorError
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.store import ForemanStore

from test_parallel_tasks import _WORKFLOW, _engine, _HeldRunner, _in_background, _runs, _seed, _until


def _commands(store: ForemanStore, task_id: str) -> list[str]:
    return [
        event.payload["command"]
        for event in store.list_events(task_id=task_id)
        if event.event_type == "engine.test_run"
    ]


def _workflow(workflow_id: str) -> str:
    return _WORKFLOW.format(needs="").replace('id = "development"', f'id = "{workflow_id}"')


def _change(database: str, **settings: object) -> None:
    with ForemanStore(database) as person:
        Mutations(person, via="tests").change_project(
            person.get_project("p"), settings=settings, host_level=True
        )


def _merges_first(root: Path, first: str, second: str) -> str:
    """A test command that passes only so that *first* merges between *second*'s test and its merge.

    *first*'s test waits until *second*'s has started, and *second*'s until
    *first*'s file is on main. Which one merges first is otherwise the
    machine's choice (FOR-F278). Each wait ends after a minute, as a failure.
    """

    first_file, second_file = (f"{title.lower().replace(' ', '-')}.txt" for title in (first, second))
    started = root / "second-test-started"
    script = root / "merges-first.sh"
    script.write_text(
        f"""if test -e {second_file}; then
  touch '{started}'
  ready() {{ git cat-file -e main:{first_file} 2>/dev/null; }}
else
  ready() {{ test -e '{started}'; }}
fi
tries=0
until ready; do
  tries=$((tries + 1))
  test $tries -lt 1200 || exit 1
  sleep 0.05
done
""",
        encoding="utf-8",
    )
    return f"sh '{script}'"


def _finish(runner: _HeldRunner, thread, titles: list[str]) -> None:
    for title in titles:
        runner.release(title)
    thread.join(timeout=120)
    assert not thread.is_alive()


@pytest.mark.parametrize(
    ("places", "first", "second"),
    [(1, "Task A", "Task B"), (2, "Task A", "Task B"), (2, "Task B", "Task A")],
)
def test_a_new_test_command_is_used_by_the_next_test_step_of_every_task(
    database: str, tmp_path: Path, places: int, first: str, second: str
) -> None:
    titles = ["Task A", "Task B"]
    # One place runs them in turn, so nothing merges between a test and its merge.
    new = "echo new" if places == 1 else _merges_first(tmp_path, first, second)
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, titles, parallel_tasks=places, test_command="echo old")
    store, engine = _engine(database, runner)
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        assert main(["config", "p", "--set", f"test_command={new}", "--db", database]) == 0
    finally:
        _finish(runner, thread, titles)
    assert "error" not in outcome, outcome
    # The task under way when it changed, and the one after it. With two places
    # the one that merges second is brought up to date and tested again
    # (ADR-0026), with the new command too.
    assert _commands(store, f"t{first[-1]}") == [new]
    assert _commands(store, f"t{second[-1]}") == [new] * places
    assert [store.get_task(t).status for t in ("tA", "tB")] == ["done", "done"]
    engine.close()
    store.close()


def test_parallel_tasks_raised_while_the_pass_runs_counts_from_the_next_task(
    database: str, tmp_path: Path
) -> None:
    titles = ["Task A", "Task B", "Task C"]
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, titles, parallel_tasks=1)
    store, engine = _engine(database, runner)
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        _change(database, parallel_tasks=2)
        runner.release("Task A")
        # Neither is let go: both start only if two run at once.
        runner.started("Task B")
        runner.started("Task C")
    finally:
        _finish(runner, thread, titles)
    assert "error" not in outcome, outcome
    result = outcome["result"]
    assert result.stop_reason == "sprint_resolved", result
    # The result names what ran before the change too.
    assert set(result.executed_task_ids) == {"tA", "tB", "tC"}
    assert result.executed_task_ids[0] == "tA"
    engine.close()
    store.close()


def test_parallel_tasks_lowered_while_the_pass_runs_starts_no_task_beyond_it(
    database: str, tmp_path: Path
) -> None:
    titles = ["Task A", "Task B", "Task C"]
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, titles, parallel_tasks=2)
    store, engine = _engine(database, runner)
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        runner.started("Task B")
        _change(database, parallel_tasks=1)
        runner.release("Task A")
        _until(lambda: store.get_task("tA").status == "done")
        # Many rounds of the pass (one fills every 0.1 s): B still runs, alone.
        time.sleep(0.5)
        assert not runner.has_started("Task C")
    finally:
        _finish(runner, thread, titles)
    assert "error" not in outcome, outcome
    assert [store.get_task(t).status for t in ("tA", "tB", "tC")] == ["done"] * 3
    [b], [c] = runner.spans["Task B"], runner.spans["Task C"]
    assert c[0] >= b[1]
    engine.close()
    store.close()


def test_a_workflow_made_and_set_while_the_pass_runs_is_the_next_tasks(
    database: str, tmp_path: Path
) -> None:
    """The pass loads the definitions again with the project: it had not loaded this workflow."""

    titles = ["Task A", "Task B"]
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, titles, parallel_tasks=1)
        save_workflow(seed, "p", _workflow("first"), changed_by="tests")
        project = seed.get_project("p")
        project.workflow_id = "first"
        seed.save_project(project)
    store = ForemanStore(database)
    engine = ForemanOrchestrator(store, agent_runners={"claude_code": runner})
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        with ForemanStore(database) as person:
            save_workflow(person, "p", _workflow("second"), changed_by="tests")
            Mutations(person, via="tests").change_project(
                person.get_project("p"), fields={"workflow_id": "second"}, host_level=True
            )
    finally:
        _finish(runner, thread, titles)
    assert "error" not in outcome, outcome
    # The task under way keeps the workflow it started with (ADR-0053).
    assert store.workflow_instance("task", "tA").workflow_id == "first"
    assert store.workflow_instance("task", "tB").workflow_id == "second"
    assert [store.get_task(t).status for t in ("tA", "tB")] == ["done", "done"]
    engine.close()
    store.close()


def test_a_change_the_pass_cannot_run_with_lets_the_running_tasks_end(
    database: str, tmp_path: Path
) -> None:
    titles = ["Task A", "Task B", "Task C"]
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, titles, parallel_tasks=2)
    store, engine = _engine(database, runner)
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        runner.started("Task B")
        with ForemanStore(database) as person:
            # Written past the check `foreman config` makes.
            project = person.get_project("p")
            project.workflow_id = "gone"
            person.save_project(project)
        time.sleep(0.5)
        assert thread.is_alive()
    finally:
        _finish(runner, thread, titles)
    assert isinstance(outcome.get("error"), OrchestratorError), outcome
    assert "Unknown workflow 'gone'" in str(outcome["error"])
    # No step was cut, and nothing new started.
    for task_id in ("tA", "tB"):
        assert [run.status for run in _runs(store, task_id, "develop")] == ["completed"]
    assert store.get_task("tC").status == "todo"
    assert store.list_leases(resource_type="task", status="active") == []
    engine.close()
    store.close()


def test_a_sprints_decision_uses_the_setting_changed_while_its_check_ran(
    database: str, tmp_path: Path
) -> None:
    """The sprint's own steps read the project again too: here the decision to finish."""

    ran, go = tmp_path / "ran", tmp_path / "go"
    with ForemanStore(database) as seed:
        seed.initialize()
        project = _seed(
            seed,
            tmp_path,
            [],
            parallel_tasks=1,
            test_command=f"touch {ran}; until test -e {go}; do sleep 0.05; done",
            settings={"sprint_workflow": "sprint_checked", "sprint_completion": "human"},
        )
        seed.save_task(
            Task(id="tA", sprint_id="s", project_id=project.id, title="Task A", status="done", task_key="P-A")
        )
    store = ForemanStore(database)
    engine = ForemanOrchestrator(store, agent_runners={"claude_code": _HeldRunner()})
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        _until(ran.exists)
        _change(database, sprint_completion="auto")
    finally:
        go.touch()
        thread.join(timeout=120)
    assert "error" not in outcome, outcome
    assert store.get_sprint("s").status == "completed"
    engine.close()
    store.close()
