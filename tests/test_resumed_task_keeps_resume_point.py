"""A resumed task keeps its resume step and carried text until a step replaces them (FOR-151).

A task blocked at its step cap, by a project limit or with its models
exhausted keeps where it was, so that raising the limit lets it carry on; a
crash between leasing the task and running its step leaves it resumable at
that step. Each is tried through the engine.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from foreman.definitions.layers import project_definitions
from foreman.definitions.workflows import WorkflowDefinition, WorkflowStep, WorkflowTransition
from foreman.domain.models import Run, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations

from resume_support import make_store_project, now_text

CARRIED = "Test output to carry into review"


def _resumed_task(sprint, project, *, step="review", counts=None, **fields) -> Task:
    return Task(
        id="task-resumed",
        sprint_id=sprint.id,
        project_id=project.id,
        title="A resumed task",
        status="in_progress",
        acceptance_criteria="- Works",
        workflow_current_step=step,
        workflow_carried_output=CARRIED,
        step_visit_counts=counts or {"develop": 1, "test": 1},
        created_at=now_text(),
        **fields,
    )


def _projects_workflow_is(store, project, wf) -> None:
    """The task runs through ``wf``: its first step pins the project's workflow (ADR-0053)."""

    if project.workflow_id != wf.id:
        project.workflow_id = wf.id
        store.save_project(project)


def _run(orch, project, wf, task, *, executed=None):
    """Lease the task and run it, answering each agent step with ``approve``."""

    _projects_workflow_is(orch.store, project, wf)
    token = orch.leases.acquire(task, project)
    assert token is not None

    def fake_exec(**kwargs):
        if executed is not None:
            executed.append(kwargs)
        return AgentExecutionResult(outcome="approve", detail="ok", status="completed", events=())

    with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec):
        return orch.run_task(project, task)


def _assert_kept(store, task_id: str, step: str = "review") -> Task:
    stored = store.get_task(task_id)
    assert stored is not None
    assert stored.workflow_current_step == step
    assert stored.workflow_carried_output == CARRIED
    return stored


def test_resumed_task_hitting_step_cap_preserves_carried_output(tmp_path: Path, database: str) -> None:
    """A resumed task at a step's max_visits cap keeps the text it was carrying."""

    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        defs = project_definitions(store, project.id)
        wf = WorkflowDefinition(
            id="capped",
            name="Capped",
            methodology="development",
            steps=(
                WorkflowStep(id="develop", role="developer", max_visits=1),
                WorkflowStep(id="done", role="_builtin:mark_done"),
            ),
            transitions=(WorkflowTransition(from_step="develop", trigger="completion:done", to_step="done"),),
            gates=(),
            fallback=None,
            source_path=Path("capped.toml"),
        )
        task = _resumed_task(sprint, project, step="develop", counts={"develop": 1})
        store.save_task(task)
        orch = ForemanOrchestrator(store, roles=defs.roles, workflows={"capped": wf})
        _run(orch, project, wf, task)

        blocked = _assert_kept(store, task.id, "develop")
        assert blocked.status == "blocked"
    finally:
        store.close()


LIMITS = {
    "task cost": ({"cost_limit_per_task_usd": 1.0}, {"cost_limit_per_task_usd": 100.0}),
    "sprint cost": ({"cost_limit_per_sprint_usd": 1.0}, {"cost_limit_per_sprint_usd": 100.0}),
    "task time": ({"time_limit_per_task_ms": 1000}, {"time_limit_per_task_ms": 10_000_000}),
    "step visits": ({"max_step_visits": 1}, {"max_step_visits": 50}),
}


@pytest.mark.parametrize("limit", sorted(LIMITS))
def test_resumed_task_blocked_by_a_project_limit_carries_on_once_it_is_raised(tmp_path: Path, database: str, limit: str) -> None:
    """The block keeps the resume step and text; unblocking after raising the limit runs that step."""

    lowered, raised = LIMITS[limit]
    store, project, sprint, _ = make_store_project(tmp_path, database, settings=dict(lowered))
    try:
        defs = project_definitions(store, project.id)
        wf = defs.workflows["development"]
        counts = {"develop": 1, "test": 1, "review": 1}
        task = _resumed_task(sprint, project, counts=counts)
        store.save_task(task)
        # A prior run used the cost and the time of the limits above.
        store.save_run(
            Run(
                id="run-prior",
                task_id=task.id,
                project_id=project.id,
                role_id="developer",
                workflow_step="develop",
                status="completed",
                outcome="done",
                agent_backend="claude_code",
                cost_usd=1.5,
                duration_ms=5000,
                created_at=now_text(),
            )
        )
        orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
        _run(orch, project, wf, task)

        blocked = _assert_kept(store, task.id)
        assert blocked.status == "blocked"

        project.settings = {**project.settings, **raised}
        store.save_project(project)
        Mutations(store, via="cli", actor="alice").unblock_task(blocked)
        unblocked = _assert_kept(store, task.id)
        assert unblocked.status == "todo"

        executed: list[dict] = []
        orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
        _run(orch, project, wf, unblocked, executed=executed)
        assert executed and executed[0]["workflow_step"] == "review"
    finally:
        store.close()


def test_resumed_task_with_its_models_exhausted_keeps_its_resume_point(tmp_path: Path, database: str) -> None:
    """A step with no model left blocks the task where it was, with its text."""

    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        defs = project_definitions(store, project.id)
        reviewer = defs.roles["code_reviewer"]
        ladder_reviewer = replace(
            reviewer,
            agent=replace(reviewer.agent, model="", model_ladder=("a", "b"), escalate_after=1),
        )
        roles = {**defs.roles, "code_reviewer": ladder_reviewer}
        wf = defs.workflows["development"]
        task = _resumed_task(sprint, project, step="review", step_failures={"review": {"a": 1, "b": 1}})
        store.save_task(task)
        orch = ForemanOrchestrator(store, roles=roles, workflows=defs.workflows)
        _run(orch, project, wf, task)

        blocked = _assert_kept(store, task.id)
        assert blocked.status == "blocked"
        # A person's decision starts the models over, and the step runs.
        Mutations(store, via="cli", actor="alice").unblock_task(blocked)
        unblocked = _assert_kept(store, task.id)
        executed: list[dict] = []
        orch = ForemanOrchestrator(store, roles=roles, workflows=defs.workflows)
        _run(orch, project, wf, unblocked, executed=executed)
        assert executed and executed[0]["workflow_step"] == "review"
    finally:
        store.close()


CRASH_POINTS = {
    "worktree": ("task_worktrees", "ensure"),
    "hold check": ("foreman.engine.workflow_runner.base.hold_of", None),
    "moved since approval": ("runner", "_moved_since_approval"),
    "worktree check": ("runner", "_task_worktree_problem"),
    "branch refresh": ("foreman.engine.workflow_runner.base.prepare_task_branch_for_step", None),
}


@pytest.mark.parametrize("point", sorted(CRASH_POINTS))
def test_crash_between_leasing_and_running_the_step_leaves_the_task_resumable(tmp_path: Path, database: str, point: str) -> None:
    """Whatever fails before the step runs, the task still names its step and carried text."""

    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        defs = project_definitions(store, project.id)
        wf = defs.workflows["development"]
        task = _resumed_task(sprint, project)
        store.save_task(task)
        orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
        owner, name = CRASH_POINTS[point]
        boom = RuntimeError("crash")
        if name is None:
            patcher = patch(owner, side_effect=boom)
        else:
            patcher = patch.object(getattr(orch, owner), name, side_effect=boom)
        with patcher, pytest.raises(RuntimeError, match="crash"):
            _run(orch, project, wf, task)

        _assert_kept(store, task.id)
    finally:
        store.close()
