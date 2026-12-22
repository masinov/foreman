"""A cap on one backend's steps at once, as a resource of the server (ADR-0051 decisions 6 and 9).

The host-level ``max_parallel_steps`` of a backend is the server's resource
``steps.<backend>``, Foreman counting that number. Every agent step of the
backend takes it with its other resources; a step over the cap waits at its
step, keeping its place, and ``foreman board`` says why. Built-in steps and
the other backend's steps do not take it.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pytest

from foreman.cli import main
from foreman.definitions.needs import plans_for_step
from foreman.definitions.roles import BACKENDS
from foreman.definitions.workflows import load_workflow_text
from foreman.domain.resources import (
    BACKEND_WORDS,
    RESOURCE_LEASE_TYPE,
    backend_steps_resource_id,
)
from foreman.domain.settings import ProjectSettings
from foreman.engine.command_holds import CommandHolds
from foreman.engine.step_resources import StepResources
from foreman.history.records import RunRecords
from foreman.mutations import MutationError
from foreman.mutations import resources
from foreman.mutations.authority import NotAllowed
from foreman.store import ForemanStore

from test_command_holds import _place, _two_tasks
from test_parallel_tasks import (
    _WORKFLOW,
    _engine,
    _goes_first,
    _HeldRunner,
    _in_background,
    _runs,
    _seed,
    _until,
)

_CAP = backend_steps_resource_id("claude_code")


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _agent_run(store: ForemanStore, task_id: str, step: str):
    [run] = [run for run in _runs(store, task_id, step) if run.agent_backend == "claude_code"]
    return run


def _event_types(store: ForemanStore, task_id: str) -> set[str]:
    return {event.event_type for event in store.list_events(task_id=task_id)}


def test_the_backends_a_cap_is_set_for_are_the_roles_backends() -> None:
    assert sorted(BACKEND_WORDS) == sorted(BACKENDS)


# --- Setting it ---------------------------------------------------------------


def test_max_parallel_steps_is_unlimited_by_default_and_set_at_the_servers_terminal(
    store: ForemanStore,
) -> None:
    assert resources.max_parallel_steps(store, "claude_code") is None
    assert store.get_resource(_CAP) is None

    # Host-level (ADR-0017): no other surface sets it.
    with pytest.raises(NotAllowed, match="host-level"):
        resources.set_max_parallel_steps(store, "claude_code", 2)

    cap = resources.set_max_parallel_steps(store, "claude-code", 2, host_level=True, actor="op")
    assert (cap.id, cap.name, cap.place, cap.decided_by, cap.holders) == (
        _CAP, "steps.claude_code", "server", "foreman", 2,
    )
    assert resources.max_parallel_steps(store, "claude_code") == 2
    assert resources.set_max_parallel_steps(store, "claude_code", "1", host_level=True).holders == 1
    assert resources.max_parallel_steps(store, "codex") is None

    for bad in (0, -1, "many"):
        with pytest.raises(MutationError, match="holders"):
            resources.set_max_parallel_steps(store, "claude_code", bad, host_level=True)
    with pytest.raises(MutationError, match="not a backend"):
        resources.set_max_parallel_steps(store, "gemini", 1, host_level=True)

    assert resources.set_max_parallel_steps(store, "claude_code", "unlimited", host_level=True) is None
    assert store.get_resource(_CAP) is None


def test_a_cap_is_never_added_used_or_removed_by_name(store: ForemanStore) -> None:
    from foreman.mutations import Mutations

    project = Mutations(store, via="tests").register_project(
        name="Alpha", repo_path="/tmp/alpha", workflow_id="development"
    )
    with pytest.raises(MutationError, match="max-parallel-steps"):
        resources.add_resource(store, "steps.claude_code", holders=1, host_level=True)
    with pytest.raises(MutationError, match="max-parallel-steps"):
        resources.add_resource(store, "steps.mine", holders=1, project_id=project.id)
    resources.set_max_parallel_steps(store, "codex", 1, host_level=True)
    with pytest.raises(MutationError, match="no project names it"):
        resources.use_server_resource(store, "steps.codex", project.id)
    with pytest.raises(MutationError, match="max-parallel-steps codex unlimited"):
        resources.remove_resource(store, "steps.codex", host_level=True)


def test_the_cli_shows_and_sets_it_and_the_list_says_what_it_caps(
    database: str, capsys
) -> None:
    assert main(["resource", "max-parallel-steps", "claude_code", "--db", database]) == 0
    assert "max_parallel_steps for claude_code: unlimited" in capsys.readouterr().out

    assert main(["resource", "max-parallel-steps", "claude_code", "2", "--db", database]) == 0
    out = capsys.readouterr().out
    assert "max_parallel_steps for claude_code: 2 (Claude Code runs 2 steps at once here)" in out

    assert main(["resource", "list", "--server", "--db", database]) == 0
    listing = capsys.readouterr().out
    assert "- steps.claude_code | the server | Foreman counts it: 2 holders at once" in listing
    assert "taken by every claude_code step (max_parallel_steps)" in listing
    assert "used by:" not in listing

    assert main(["resource", "max-parallel-steps", "codex", "x", "--db", database]) == 1
    assert "holders" in capsys.readouterr().err
    assert main(["resource", "max-parallel-steps", "claude_code", "unlimited", "--db", database]) == 0
    assert "unlimited" in capsys.readouterr().out


# --- Which steps take it ------------------------------------------------------


def test_only_an_agent_step_of_the_capped_backend_takes_it(store: ForemanStore, tmp_path: Path) -> None:
    project = _seed(store, tmp_path, ["Task A"])
    task = store.get_task("tA")
    workflow = load_workflow_text(_WORKFLOW.format(needs=""), "parallel")
    settings = ProjectSettings.from_raw(project.settings)
    develop, test = workflow.get_step("develop"), workflow.get_step("test")

    # Unlimited: nothing is taken.
    assert plans_for_step(store, project, task, develop, settings, backend="claude_code").needs == ()

    resources.set_max_parallel_steps(store, "claude_code", 1, host_level=True)
    planned = plans_for_step(store, project, task, develop, settings, backend="claude_code")
    assert planned.needs == ("steps.claude_code",)
    assert planned.plans == ((_CAP,),)
    # Another backend's step, and a built-in, take nothing.
    assert plans_for_step(store, project, task, develop, settings, backend="codex").needs == ()
    assert plans_for_step(store, project, task, test, settings, backend="claude_code").needs == ()
    assert plans_for_step(store, project, task, test, settings).needs == ()


def test_a_command_hold_is_not_refused_for_the_backends_cap_its_step_holds(
    store: ForemanStore,
) -> None:
    (alpha, first), (beta, second) = _two_tasks(store)
    resources.set_max_parallel_steps(store, "claude_code", 2, host_level=True)
    # Alpha's step holds a Claude Code place; Beta's command holds staging.
    taken = store.take_resources(
        project_id=alpha.id, task_id=first.id, step="develop", holder_id="tests",
        lease_token="step-token", needs=("steps.claude_code",), plans=((_CAP,),),
    )
    assert taken.ready
    holds = CommandHolds(store)
    assert holds.ask(_place(beta, second), "staging")["state"] == "held"
    # Alpha's command waits its turn: the cap is taken only at a step's start,
    # so no task waits for it while holding staging.
    answer = holds.ask(_place(alpha, first), "staging")
    assert answer["state"] == "waiting", answer


# --- The engine ---------------------------------------------------------------


def _slow_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stretch the moments a busy server stretches (FOR-328).

    A wait is open in the store before its event is written, and a step that
    ended gave its resource back before the task's next step is on record.
    """

    record_wait = StepResources._record_wait
    create_running_run = RunRecords.create_running_run

    def record_wait_late(self, *args, **kwargs):
        time.sleep(1.5)
        return record_wait(self, *args, **kwargs)

    def create_test_run_late(self, *args, **kwargs):
        if kwargs["workflow_step"] == "test":
            time.sleep(1.5)
        return create_running_run(self, *args, **kwargs)

    monkeypatch.setattr(StepResources, "_record_wait", record_wait_late)
    monkeypatch.setattr(RunRecords, "create_running_run", create_test_run_late)


@pytest.mark.parametrize(
    ("first", "busy"), [("A", False), ("B", False), ("B", True)], ids=["A-first", "B-first", "busy"]
)
def test_with_a_cap_of_one_the_second_claude_code_step_starts_when_the_first_ends(
    database: str,
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    busy: bool,
) -> None:
    """The task's criterion: a cap of 1 for Claude Code and two places.

    The second Claude Code step starts only when the first ends, while a
    built-in step of the other task (its test run) runs.
    """

    # A test run lasts until the test has seen the other task's develop step
    # beside it, however long that step takes to start.
    gate = tmp_path / "tests-may-end"
    test_command = f"until [ -e {gate} ]; do sleep 0.05; done"
    second = "B" if first == "A" else "A"
    runner = _HeldRunner()
    _goes_first(monkeypatch, runner, f"Task {first}")
    if busy:
        _slow_down(monkeypatch)
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B"], test_command=test_command)
        resources.set_max_parallel_steps(seed, "claude_code", 1, host_level=True)
    store, engine = _engine(database, runner)
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        # Both have a place; one takes Claude Code's one step.
        runner.started(f"Task {first}")
        # The other waits at develop for it: its wait is recorded, then the
        # step it is parked at.
        _until(lambda: "engine.resource_wait" in _event_types(store, f"t{second}"))
        _until(lambda: store.get_task(f"t{second}").workflow_current_step == "develop")
        # Time for a second step that should not start to do so.
        time.sleep(0.5)
        assert not runner.has_started(f"Task {second}")
        waiting = store.get_task(f"t{second}")
        assert (waiting.status, waiting.workflow_current_step) == ("in_progress", "develop")
        [wait] = [e for e in store.list_events(task_id=f"t{second}") if e.event_type == "engine.resource_wait"]
        assert "Claude Code runs 1 step at once here" in wait.payload["reason"]
        assert f"held by P-{first}" in wait.payload["reason"]

        # foreman board says why it waits.
        assert main(["board", "p", "--db", database]) == 0
        board = capsys.readouterr().out
        assert (
            "waits_for_resources=steps.claude_code (Claude Code runs 1 step at once here; "
            f"held by P-{first})"
        ) in board

        # Its develop ends; its test run (a built-in) runs while the other develops.
        runner.release(f"Task {first}")
        runner.started(f"Task {second}")
        _until(lambda: "running" in {run.status for run in _runs(store, f"t{first}", "test")})
        assert _agent_run(store, f"t{second}", "develop").status == "running"
        gate.touch()
        runner.release(f"Task {second}")
    finally:
        gate.touch()
        runner.release("Task A")
        runner.release("Task B")
        thread.join(timeout=180)
    assert "error" not in outcome, outcome
    assert store.get_task("tA").status == "done"
    assert store.get_task("tB").status == "done"

    [a], [b] = runner.spans[f"Task {first}"], runner.spans[f"Task {second}"]
    # Never two Claude Code steps at once: the second began after the first's develop ended.
    assert b[0] >= a[1]
    assert runner.most_at_once == 1
    # The second's develop began after the first's ended (the store's times, one clock).
    a_develop = _agent_run(store, f"t{first}", "develop")
    b_develop = _agent_run(store, f"t{second}", "develop")
    assert _at(b_develop.started_at) >= _at(a_develop.completed_at)

    # Each develop step held the cap, and gave it back.
    holders = [
        lease.task_id
        for lease in store.list_leases(resource_type=RESOURCE_LEASE_TYPE)
        if lease.resource_id == _CAP
    ]
    assert sorted(holders) == ["tA", "tB"]
    assert store.list_leases(resource_type=RESOURCE_LEASE_TYPE, status="active") == []
    # A merge that waited its turn says so too: this is develop's.
    [waited] = [
        event
        for event in store.list_events(task_id=f"t{second}")
        if event.event_type == "engine.resource_waited" and event.payload["step"] == "develop"
    ]
    assert waited.payload["waited"][0]["name"] == "steps.claude_code"
    engine.close()
    store.close()
