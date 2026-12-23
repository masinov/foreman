"""The engine runs up to ``parallel_tasks`` tasks of a project at once (ADR-0051 decisions 1, 2 and 5).

An integration test with a stand-in for Claude Code shared by every place:
each task's develop step runs until the test lets it go, so what runs at the
same time is what the test sees. Then what the places' threads share, one
test each: the store, the process registry and the runners.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from engine_support import DEV_REPORT, SEEDED_CRITERIA
from foreman.cli import main
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.definitions.workflows import load_workflow_text
from foreman.domain.models import Project, Sprint, Task
from foreman.domain.resources import RESOURCE_LEASE_TYPE
from foreman.domain.settings import ProjectSettings, places_in_force
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.resident import ResidentEngine
from foreman.engine.task_writes import TaskWrites
from foreman.mutations import MutationError, Mutations
from foreman.mutations import resources
from foreman.runner import AgentRunConfig, ClaudeCodeRunner
from foreman.runner.base import AgentEvent
from foreman.runner.process import live_processes_for, task_scope, terminate_task
from foreman.store import ForemanStore


_WORKFLOW = """
[workflow]
id = "development"
name = "Parallel"
methodology = "development"

[[steps]]
id = "develop"
role = "developer"

[[steps]]
id = "test"
role = "_builtin:run_tests"
{needs}

[[steps]]
id = "merge_approval"
role = "_builtin:human_gate"
policy = "merge_approval"

[[steps]]
id = "merge"
role = "_builtin:merge"
requires = ["tests_passed", "code_review"]

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"

[[transitions]]
from = "test"
trigger = "completion:success"
to = "merge_approval"

[[transitions]]
from = "test"
trigger = "completion:failure"
to = "develop"
carry_output = true

[[transitions]]
from = "merge_approval"
trigger = "completion:approve"
to = "merge"

[[transitions]]
from = "merge_approval"
trigger = "completion:deny"
to = "develop"
carry_output = true

[[transitions]]
from = "merge"
trigger = "completion:success"
to = "done"

[[transitions]]
from = "merge"
trigger = "completion:updated"
to = "test"

[[transitions]]
from = "merge"
trigger = "completion:conflict"
to = "develop"
carry_output = true

[[transitions]]
from = "merge"
trigger = "completion:failure"
to = "develop"
carry_output = true
"""


class _HeldRunner:
    """Claude Code's stand-in, one for every place: a develop step runs until it is let go.

    It knows a task by the title in its prompt, says when each started,
    commits one file of its own in the task's worktree and records the span
    of each step it ran.
    """

    def __init__(self, *, hold: bool = True) -> None:
        self.hold = hold
        self._lock = threading.Lock()
        self._started: dict[str, threading.Event] = {}
        self._release: dict[str, threading.Event] = {}
        self.spans: dict[str, list[tuple[float, float]]] = {}
        #: How many steps ran at once, at most.
        self.most_at_once = 0
        self._now = 0

    def _event(self, table: dict[str, threading.Event], title: str) -> threading.Event:
        with self._lock:
            return table.setdefault(title, threading.Event())

    def started(self, title: str, seconds: float = 60.0) -> None:
        assert self._event(self._started, title).wait(seconds), f"{title} never started"

    def has_started(self, title: str) -> bool:
        return self._event(self._started, title).is_set()

    def release(self, title: str) -> None:
        self._event(self._release, title).set()

    def run(self, config: AgentRunConfig):
        title = re.search(r"## Task: (.+)", config.prompt).group(1).strip()
        begun = time.monotonic()
        with self._lock:
            self._now += 1
            self.most_at_once = max(self.most_at_once, self._now)
        try:
            self._event(self._started, title).set()
            release = self._event(self._release, title)
            while self.hold and not release.wait(0.05):
                yield AgentEvent("agent.tick", payload={})
            work = Path(config.working_dir)
            slug = title.lower().replace(" ", "-")
            (work / f"{slug}.txt").write_text(f"{title}\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=work, check=True, capture_output=True)
            subprocess.run(
                ["git", "commit", "-qm", f"feat: {title}"], cwd=work, check=True, capture_output=True
            )
            with self._lock:
                self.spans.setdefault(title, []).append((begun, time.monotonic()))
        finally:
            with self._lock:
                self._now -= 1
        yield AgentEvent(
            "agent.message",
            payload={"text": f"Done.\n{DEV_REPORT}\nTASK_COMPLETE", "phase": "assistant"},
        )
        yield AgentEvent(
            "agent.completed",
            payload={"session_id": f"s-{title}", "cost_usd": 0.0, "duration_ms": 1, "token_count": 1},
        )


def _repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    for args in (
        ("init",),
        ("checkout", "-b", "main"),
        ("config", "user.email", "t@example.com"),
        ("config", "user.name", "T"),
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# r\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def _seed(
    store: ForemanStore,
    root: Path,
    titles: list[str],
    *,
    parallel_tasks: int = 2,
    test_command: str = "true",
    task_types: dict[str, str] | None = None,
    settings: dict | None = None,
) -> Project:
    project = Project(
        id="p",
        name="Parallel",
        repo_path=str(_repo(root)),
        workflow_id="development",
        default_branch="main",
        settings={
            "task_selection_mode": "directed",
            "test_command": test_command,
            "completion_guard_enabled": False,
            "parallel_tasks": parallel_tasks,
            **(settings or {}),
        },
    )
    store.save_project(project)
    store.save_sprint(Sprint(id="s", project_id="p", title="S", status="active"))
    for index, title in enumerate(titles):
        letter = title.split()[-1]
        store.save_task(
            Task(
                id=f"t{letter}",
                sprint_id="s",
                project_id="p",
                title=title,
                status="todo",
                task_key=f"P-{letter}",
                task_type=(task_types or {}).get(title, "feature"),
                order_index=index,
                acceptance_criteria=SEEDED_CRITERIA,
            )
        )
    return project


def _engine(database: str, runner: _HeldRunner, *, needs: str = "") -> tuple[ForemanStore, ForemanOrchestrator]:
    store = ForemanStore(database)
    orchestrator = ForemanOrchestrator(
        store,
        roles=load_roles(default_roles_dir()),
        workflows={"development": load_workflow_text(_WORKFLOW.format(needs=needs), "parallel")},
        agent_runners={"claude_code": runner},
    )
    orchestrator.place_tick_seconds = 0.05
    orchestrator.place_fill_seconds = 0.1
    return store, orchestrator


def _in_background(target, *args):
    outcome: dict[str, object] = {}

    def body() -> None:
        try:
            outcome["result"] = target(*args)
        except BaseException as exc:  # noqa: BLE001 - the test reads it
            outcome["error"] = exc

    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    return thread, outcome


def _until(predicate, seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("the condition never held")
        time.sleep(0.05)


def _goes_first(monkeypatch: pytest.MonkeyPatch, runner: _HeldRunner, title: str) -> None:
    """Make *title*'s develop step start before any other task's place does anything.

    The places are threads, and which one gets ahead is the machine's choice:
    a test that must hold whichever does runs once with each (FOR-328).
    """

    run_task = ForemanOrchestrator._run_task_isolated

    def run_in_turn(self: ForemanOrchestrator, project: Project, task: Task) -> Task:
        if task.title != title:
            runner.started(title)
        return run_task(self, project, task)

    monkeypatch.setattr(ForemanOrchestrator, "_run_task_isolated", run_in_turn)


def _overlap(first: tuple[float, float], second: tuple[float, float]) -> bool:
    return first[0] < second[1] and second[0] < first[1]


def _runs(store: ForemanStore, task_id: str, step: str):
    return [run for run in store.list_runs(task_id=task_id) if run.workflow_step == step]


# --- Settings ----------------------------------------------------------------


def test_parallel_tasks_defaults_to_one_and_is_cut_to_the_hosts_ceiling() -> None:
    assert places_in_force(ProjectSettings.from_raw({})) == 1
    assert places_in_force(ProjectSettings.from_raw({"parallel_tasks": 2})) == 2
    assert places_in_force(ProjectSettings.from_raw({"parallel_tasks": 9})) == 3
    assert places_in_force(
        ProjectSettings.from_raw({"parallel_tasks": 9, "max_parallel_tasks": 5})
    ) == 5


def test_parallel_tasks_at_or_above_the_worktree_cap_is_refused_on_save(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, ["Task A"], parallel_tasks=1)
        mutations = Mutations(store, via="tests")

        def change(settings: dict, *, host_level: bool = False) -> None:
            mutations.change_project(
                store.get_project(project.id), settings=settings, host_level=host_level
            )

        change({"parallel_tasks": 3})
        with pytest.raises(MutationError, match="at or above max_live_worktrees"):
            change({"parallel_tasks": 4})
        # Lowering the cap under it is refused too; switching the cap off is not.
        with pytest.raises(MutationError, match="at or above max_live_worktrees"):
            change({"max_live_worktrees": 3})
        change({"max_live_worktrees": 0})
        change({"parallel_tasks": 8})
        # One place keeps whatever cap it had.
        change({"parallel_tasks": 1, "max_live_worktrees": 1})
        # The ceiling is the operator's (ADR-0017).
        with pytest.raises(MutationError, match="max_parallel_tasks"):
            change({"max_parallel_tasks": 5})
        change({"max_parallel_tasks": 5}, host_level=True)
        assert store.get_project(project.id).settings["max_parallel_tasks"] == 5


# --- The places --------------------------------------------------------------


@pytest.mark.parametrize("goes_first", ["Task A", "Task B"])
def test_two_tasks_steps_overlap_and_a_third_waits_for_a_free_place(
    database: str, tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch, goes_first: str
) -> None:
    runner = _HeldRunner()
    _goes_first(monkeypatch, runner, goes_first)
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B", "Task C"])
    store, engine = _engine(database, runner)
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        runner.started("Task B")
        # Both develop at once; the third waits, todo, for a free place. The
        # pause only gives a third that should not start the time to: both
        # steps' runs are on record before their agents start.
        time.sleep(0.5)
        assert not runner.has_started("Task C")
        assert store.get_task("tC").status == "todo"
        assert {task.status for task in (store.get_task("tA"), store.get_task("tB"))} == {
            "in_progress"
        }

        # foreman board lists every running task.
        assert main(["board", "p", "--db", database]) == 0
        board = capsys.readouterr().out
        # In the order their steps started.
        order = ("P-A", "P-B") if goes_first == "Task A" else ("P-B", "P-A")
        assert f"Running (2): {order[0]} develop, {order[1]} develop" in board, board
        assert "Places: 2 at once (parallel_tasks=2; up to 3 on this server)" in board

        runner.release("Task A")
        _until(lambda: store.get_task("tA").status == "done")
        runner.started("Task C")
        runner.release("Task B")
        runner.release("Task C")
    finally:
        for title in ("Task A", "Task B", "Task C"):
            runner.release(title)
        thread.join(timeout=120)
    assert "error" not in outcome, outcome
    result = outcome["result"]
    assert result.stop_reason == "sprint_resolved", result
    assert [store.get_task(t).status for t in ("tA", "tB", "tC")] == ["done", "done", "done"]
    # A task whose merge waits its turn gives its thread up and is placed again.
    assert set(result.executed_task_ids) == {"tA", "tB", "tC"}
    [a], [b], [c] = runner.spans["Task A"], runner.spans["Task B"], runner.spans["Task C"]
    assert _overlap(a, b)
    # C started only once A's place was free: after A ended, never beside both.
    assert c[0] >= a[1]
    assert runner.most_at_once == 2
    # Every lease went back.
    assert store.list_leases(resource_type="task", status="active") == []
    engine.close()
    store.close()


def test_a_task_stopped_at_the_merge_gate_keeps_its_place_and_the_other_runs(
    database: str, tmp_path: Path
) -> None:
    runner = _HeldRunner(hold=False)
    with ForemanStore(database) as seed:
        seed.initialize()
        # A fix waits for a person at its merge; features merge on their own.
        _seed(
            seed,
            tmp_path,
            ["Task G", "Task A", "Task B"],
            task_types={"Task G": "fix"},
            settings={"policy_rules": {"fix": {"merge_approval": "human"}}},
        )
    store, engine = _engine(database, runner)
    result = engine.run_project("p")

    gated = store.get_task("tG")
    assert (gated.status, gated.workflow_current_step) == ("blocked", "merge_approval")
    assert store.get_task("tA").status == "done"
    assert store.get_task("tB").status == "done"
    assert result.stop_reason == "waiting_for_decision", result
    assert "P-G waits for a decision" in result.detail
    # G held one place all along: A and B never ran at once, B started after A was done.
    a_done = max(run.completed_at for run in _runs(store, "tA", "done"))
    b_develop = min(run.started_at for run in _runs(store, "tB", "develop"))
    assert b_develop >= a_done
    # Its lease went back; the gate holds the place, not a lease.
    assert store.list_leases(resource_type="task", status="active") == []
    engine.close()
    store.close()


def test_a_users_stop_on_one_task_leaves_the_others_step_running(
    database: str, tmp_path: Path
) -> None:
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B"])
    store, engine = _engine(database, runner)
    resident = ResidentEngine(store=store, project_id="p", orchestrator=engine, poll_seconds=0.1)
    thread, outcome = _in_background(lambda: resident.run(once=True))
    try:
        runner.started("Task A")
        runner.started("Task B")
        with ForemanStore(database) as person:
            Mutations(person, via="tests").pause_task(person.get_task("tA"), mode="now")
        _until(lambda: any(run.status == "killed" for run in _runs(store, "tA", "develop")))
        _until(lambda: any(
            event.event_type == "engine.task_stopped" for event in store.list_events(task_id="tA")
        ))
        # B's step goes on: its run is still running, and nothing of B was killed.
        time.sleep(0.3)
        assert [run.status for run in _runs(store, "tB", "develop")] == ["running"]
        assert not runner.spans.get("Task B")
        runner.release("Task B")
    finally:
        runner.release("Task A")
        runner.release("Task B")
        thread.join(timeout=120)
    assert "error" not in outcome, outcome
    stopped = store.get_task("tA")
    assert (stopped.status, stopped.workflow_current_step) == ("in_progress", "develop")
    assert stopped.paused_at and stopped.pause_mode == "now"
    # The cut visit is not counted against the step.
    assert stopped.step_visit_counts.get("develop", 0) == 0
    assert store.get_task("tB").status == "done"
    assert store.list_leases(resource_type="task", status="active") == []
    engine.close()
    store.close()


def test_a_block_asked_for_during_a_step_outlives_the_places_next_save(
    database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FOR-F64: the place that runs the task applies its Block, not the scheduler beside it.

    The place is kept between the end of its step's run and its closing write
    of the task until the scheduler has made a whole choice: no run of the
    task is running then, and the place still holds it in memory, in progress.
    """

    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B"])
    store, engine = _engine(database, runner)

    begun = 0
    ended: set[int] = set()
    choosing = engine.selector.select_for_places

    def select_for_places(*args, **kwargs):
        nonlocal begun
        begun += 1
        number = begun
        choice = choosing(*args, **kwargs)
        ended.add(number)
        return choice

    monkeypatch.setattr(engine.selector, "select_for_places", select_for_places)

    between: list[tuple[str, str | None]] = []
    adopt_edits = TaskWrites.adopt_edits

    def adopt_edits_late(self: TaskWrites, task: Task) -> None:
        # Called once the step's run is closed, before the task is saved.
        if task.id == "tA" and not between:
            assert self.store.list_runs(task_id="tA", status="running") == []
            seen = begun
            _until(lambda: any(number > seen for number in ended))
            stored = self.store.get_task("tA")
            between.append((stored.status, stored.block_requested))
        adopt_edits(self, task)

    monkeypatch.setattr(TaskWrites, "adopt_edits", adopt_edits_late)

    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        runner.started("Task B")
        with ForemanStore(database) as person:
            Mutations(person, via="tests", actor="ana").block_task(
                person.get_task("tA"), "wrong approach"
            )
        runner.release("Task A")
        # The place lets A go: its lease is back, whatever became of the task.
        _until(
            lambda: "tA"
            not in {lease.resource_id for lease in store.list_leases(resource_type="task", status="active")}
        )
        blocked = store.get_task("tA")
        # B's step ran all along: the scheduler went on choosing beside it.
        assert [run.status for run in _runs(store, "tB", "develop")] == ["running"]
    finally:
        runner.release("Task A")
        runner.release("Task B")
        thread.join(timeout=120)
    assert "error" not in outcome, outcome
    # The task never went on: neither tested nor merged.
    assert _runs(store, "tA", "test") == []
    assert _runs(store, "tA", "merge") == []
    assert (blocked.status, blocked.blocked_reason) == ("blocked", "wrong approach")
    assert blocked.block_requested is None and blocked.workflow_current_step is None
    # The scheduler left the request to the place while the place had the task.
    assert between == [("in_progress", "wrong approach")]
    # It stays so to the end of the pass, and the other task was not held.
    assert store.get_task("tA").status == "blocked"
    assert store.get_task("tB").status == "done"
    assert store.list_leases(resource_type="task", status="active") == []
    engine.close()
    store.close()


def test_a_shutdown_command_cuts_every_places_step_and_leaves_each_task_resumable(
    database: str, tmp_path: Path
) -> None:
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B"])
    store, engine = _engine(database, runner)
    resident = ResidentEngine(store=store, project_id="p", orchestrator=engine, poll_seconds=0.1)
    thread, outcome = _in_background(resident.run)
    try:
        runner.started("Task A")
        runner.started("Task B")
        with ForemanStore(database) as person:
            person.enqueue_engine_command(project_id="p", command="shutdown", requested_by="tests")
        thread.join(timeout=60)
        assert not thread.is_alive()
    finally:
        runner.release("Task A")
        runner.release("Task B")
        thread.join(timeout=60)
    assert "error" not in outcome, outcome
    assert outcome["result"].stop_reason == "stopped", outcome["result"]
    for task_id in ("tA", "tB"):
        task = store.get_task(task_id)
        assert (task.status, task.workflow_current_step) == ("in_progress", "develop")
        # Its agent's run was cut (the others are the engine's notes at the step).
        statuses = [run.status for run in _runs(store, task_id, "develop") if run.agent_backend == "claude_code"]
        assert statuses == ["killed"], statuses
    assert store.list_leases(resource_type="task", status="active") == []
    [command] = store.list_engine_commands("p", limit=10)
    assert command.status == "completed"
    engine.close()
    store.close()


def test_two_tasks_that_need_one_resource_take_turns_while_their_other_steps_overlap(
    database: str, tmp_path: Path
) -> None:
    log = tmp_path / "tests.log"
    # Each test run says when it started and ended, and lasts long enough to
    # be met by the other task's if they could run at once.
    test_command = (
        f'echo "start $(date +%s.%N)" >> {log}; sleep 0.6; echo "end $(date +%s.%N)" >> {log}'
    )
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        project = _seed(seed, tmp_path, ["Task A", "Task B"], test_command=test_command)
        resources.add_resource(seed, "staging", holders=1, project_id=project.id, host_level=True)
    store, engine = _engine(database, runner, needs='needs = ["staging"]')
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        # Both develop at once, then are let go together.
        runner.started("Task A")
        runner.started("Task B")
        runner.release("Task A")
        runner.release("Task B")
    finally:
        runner.release("Task A")
        runner.release("Task B")
        thread.join(timeout=180)
    assert "error" not in outcome, outcome
    assert store.get_task("tA").status == "done"
    assert store.get_task("tB").status == "done"
    [a], [b] = runner.spans["Task A"], runner.spans["Task B"]
    assert _overlap(a, b)
    # The test runs took turns at staging: no two of them overlap.
    lines = log.read_text(encoding="utf-8").split()
    marks = [(lines[i], float(lines[i + 1])) for i in range(0, len(lines), 2)]
    spans = [(marks[i][1], marks[i + 1][1]) for i in range(0, len(marks), 2)]
    assert [mark[0] for mark in marks] == ["start", "end"] * len(spans)
    assert len(spans) >= 2
    staging = store.find_resource("staging", project_id="p").id
    holders = [
        lease.task_id
        for lease in store.list_leases(resource_type=RESOURCE_LEASE_TYPE)
        if lease.resource_id == staging
    ]
    assert {"tA", "tB"} <= set(holders)
    assert store.list_leases(resource_type=RESOURCE_LEASE_TYPE, status="active") == []
    engine.close()
    store.close()


def test_run_next_waits_for_a_free_place(database: str, tmp_path: Path) -> None:
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B", "Task C"])
    store, engine = _engine(database, runner)
    resident = ResidentEngine(store=store, project_id="p", orchestrator=engine, poll_seconds=0.1)
    thread, outcome = _in_background(lambda: resident.run(once=True))
    try:
        runner.started("Task A")
        runner.started("Task B")
        with ForemanStore(database) as person:
            command = person.enqueue_engine_command(
                project_id="p", command="run_task", task_id="tC", requested_by="tests"
            )
        # Every place is taken: it waits, and does not take a third.
        _until(lambda: store.get_engine_command(command.id).status == "acknowledged")
        time.sleep(0.4)
        assert not runner.spans and not runner.has_started("Task C")
        runner.release("Task B")
        runner.started("Task C")
        _until(lambda: store.get_engine_command(command.id).status == "completed")
        assert "was started" in store.get_engine_command(command.id).result_detail
        runner.release("Task A")
        runner.release("Task C")
    finally:
        for title in ("Task A", "Task B", "Task C"):
            runner.release(title)
        thread.join(timeout=120)
    assert "error" not in outcome, outcome
    assert runner.most_at_once == 2
    assert [store.get_task(t).status for t in ("tA", "tB", "tC")] == ["done"] * 3
    engine.close()
    store.close()


# --- What the places' threads share -------------------------------------------


def test_each_place_has_a_store_of_its_own_and_the_tasks_lease_is_handed_to_it(
    database: str, tmp_path: Path
) -> None:
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        project = _seed(seed, tmp_path, ["Task A"])
    store, engine = _engine(database, runner)
    first, second = engine.open_place(), engine.open_place()
    try:
        # Its own store and leases, the same engine, runners and executor.
        assert len({id(engine.store), id(first.store), id(second.store)}) == 3
        assert first.store.location == engine.store.location
        assert first.leases is not engine.leases and first.holder_id == engine.holder_id
        assert first.agent_runners["claude_code"] is runner
        assert first.builtin_executor is engine.builtin_executor

        task = store.get_task("tA")
        assert engine.leases.acquire(task, project) is not None
        assert engine.leases.hand_over(task.id, project.id, first.leases)
        assert not engine.leases.holds(task.id) and first.leases.holds(task.id)
        # The place writes the task under the lease; the engine's store no
        # longer fences it, and the place's does.
        assert task.id in first.store._task_fences and task.id not in store._task_fences
        held = first.store.get_task(task.id)
        held.status = "in_progress"
        first.tasks.save(held)
        assert store.get_task(task.id).status == "in_progress"

        # Two places write at once, each in its own transaction.
        errors: list[BaseException] = []

        def write(place, n: int) -> None:
            try:
                for index in range(20):
                    place.records.emit_project_event(project.id, "test.parallel_write", {"n": n, "i": index})
            except BaseException as exc:  # noqa: BLE001 - the test reads it
                errors.append(exc)

        threads = [threading.Thread(target=write, args=(place, n)) for n, place in enumerate((first, second))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert errors == []
        written = [e for e in store.list_events(project_id=project.id) if e.event_type == "test.parallel_write"]
        assert len(written) == 40

        # Back to the engine, which releases it.
        assert first.leases.hand_over(task.id, project.id, engine.leases)
        engine.release_task(task.id)
        assert store.list_leases(resource_type="task", status="active") == []
    finally:
        for place in (first, second):
            place.close()
            place.store.close()
        engine.close()
        store.close()


def test_processes_started_by_two_threads_are_each_their_tasks() -> None:
    """The process registry: a Stop from either thread ends its task's processes only."""

    from foreman.runner.process import ManagedProcess, popen_kwargs

    made: dict[str, ManagedProcess] = {}
    ready = threading.Barrier(2)

    def place(task_id: str) -> None:
        with task_scope(task_id):
            ready.wait()
            made[task_id] = ManagedProcess(
                subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **popen_kwargs(cwd=".")),
                name=task_id,
                tick_seconds=0.2,
            )

    threads = [threading.Thread(target=place, args=(task_id,)) for task_id in ("task-a", "task-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    try:
        assert made["task-a"].task_id == "task-a" and made["task-b"].task_id == "task-b"
        assert terminate_task("task-a", grace_seconds=1.0) == 1
        assert not made["task-a"].is_running()
        assert made["task-b"].is_running()
        assert live_processes_for("task-b") == 1
    finally:
        made["task-b"].close()
        made["task-a"].close()
    assert live_processes_for("task-a") == live_processes_for("task-b") == 0


def test_one_claude_code_runner_serves_two_places_at_once(tmp_path: Path) -> None:
    """The runners keep no state of a run: two runs from two threads each get their own."""

    gate = tmp_path / "go"
    script = (
        "import json, os, sys, time\n"
        "sys.stdin.read()\n"
        f"while not os.path.exists({str(gate)!r}): time.sleep(0.02)\n"
        "print(json.dumps({'type': 'result', 'result': 'TASK_COMPLETE', "
        "'session_id': 'session-' + os.path.basename(os.getcwd()), 'is_error': False}), flush=True)\n"
    )

    def factory(command, **kwargs):
        return subprocess.Popen([sys.executable, "-c", script], **kwargs)

    runner = ClaudeCodeRunner(popen_factory=factory, which=lambda name: "/usr/bin/claude", tick_seconds=0.05)
    results: dict[str, list[AgentEvent]] = {}
    both_running = threading.Barrier(3)

    def place(name: str) -> None:
        work = tmp_path / name
        work.mkdir()
        config = AgentRunConfig(
            backend="claude_code",
            prompt=f"## Task: {name}",
            working_dir=work,
            model=None,
            session_id=None,
            permission_mode="bypassPermissions",
            timeout_seconds=60,
            max_cost_usd=0.0,
        )
        with task_scope(name):
            events = runner.run(config)
            first = next(events)
            both_running.wait(timeout=30)
            results[name] = [first, *events]

    threads = [threading.Thread(target=place, args=(name,)) for name in ("one", "two")]
    for thread in threads:
        thread.start()
    both_running.wait(timeout=30)
    # Both children run at once, each the process of its own task.
    assert live_processes_for("one") == 1 and live_processes_for("two") == 1
    gate.touch()
    for thread in threads:
        thread.join(timeout=60)
    for name in ("one", "two"):
        [completed] = [e for e in results[name] if e.event_type == "agent.completed"]
        assert completed.payload["session_id"] == f"session-{name}"
    assert live_processes_for("one") == live_processes_for("two") == 0


def test_with_one_place_the_pass_runs_one_task_at_a_time(database: str, tmp_path: Path) -> None:
    runner = _HeldRunner(hold=False)
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B"], parallel_tasks=1)
    store, engine = _engine(database, runner)
    engine.open_place = None  # type: ignore[assignment] - one place opens none
    result = engine.run_project("p")
    assert result.executed_task_ids == ("tA", "tB")
    assert runner.most_at_once == 1
    engine.close()
    store.close()


def test_the_board_json_lists_the_running_tasks_and_the_places(
    database: str, tmp_path: Path, capsys
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _seed(store, tmp_path, ["Task A"])
    assert main(["board", "p", "--db", database, "--json"]) == 0
    board = json.loads(capsys.readouterr().out)
    assert board["running"] == []
    assert board["places"] == {"parallel_tasks": 2, "max_parallel_tasks": 3, "in_force": 2}
    assert main(["board", "p", "--db", database]) == 0
    assert "Running (0): none" in capsys.readouterr().out


def test_an_engine_error_in_the_pass_cuts_every_place_and_leaves_no_lease(
    database: str, tmp_path: Path
) -> None:
    runner = _HeldRunner()
    with ForemanStore(database) as seed:
        seed.initialize()
        _seed(seed, tmp_path, ["Task A", "Task B"])
    store, engine = _engine(database, runner)
    broken = threading.Event()
    reading = engine._tasks_at_gate

    def tasks_at_gate(project):
        if broken.is_set():
            raise RuntimeError("the engine's own error")
        return reading(project)

    engine._tasks_at_gate = tasks_at_gate  # type: ignore[method-assign]
    thread, outcome = _in_background(engine.run_project, "p")
    try:
        runner.started("Task A")
        runner.started("Task B")
        broken.set()
        thread.join(timeout=60)
    finally:
        runner.release("Task A")
        runner.release("Task B")
        thread.join(timeout=60)
    assert isinstance(outcome.get("error"), RuntimeError), outcome
    for task_id in ("tA", "tB"):
        statuses = [run.status for run in _runs(store, task_id, "develop") if run.agent_backend == "claude_code"]
        assert statuses == ["killed"], statuses
        assert store.get_task(task_id).workflow_current_step == "develop"
    assert store.list_leases(resource_type="task", status="active") == []
    engine.close()
    store.close()
