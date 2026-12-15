"""A task keeps the workflow it started with (ADR-0053 decision 1).

Its first step pins the definition in a workflow instance; every later step,
and every reader of its workflow, reads the pinned one. A run records the
version of its role's definition. A task under way before instances were
kept gets one at its next step.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from unittest.mock import patch

from foreman.cli import main
from foreman.definitions.layers import project_definitions, save_workflow
from foreman.data import WORKFLOWS_DIR
from foreman.definitions.roles import branch_role_ids, ladder_room_of, role_digest, write_scopes_of
from foreman.definitions.task_workflow import (
    describe_task_workflow,
    pin_task_workflow,
    task_workflow,
)
from foreman.definitions.workflows import (
    TaskTemplate,
    WorkflowDefinition,
    WorkflowFallback,
    WorkflowGate,
    WorkflowStep,
    WorkflowTransition,
    load_workflow_text,
    workflow_digest,
    workflow_text,
)
from foreman.domain.merge_requirements import MergeRequirement
from foreman.domain.models import Task
from foreman.engine.builtins.base import BuiltinResult
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations

from resume_support import make_store_project, now_text


def _secure_as_development(roles) -> WorkflowDefinition:
    """The project's development workflow edited: a security review after the code review."""

    text = (WORKFLOWS_DIR / "development_secure.toml").read_text(encoding="utf-8")
    return load_workflow_text(
        text.replace('id = "development_secure"', 'id = "development"', 1),
        "development.toml",
        available_role_ids=set(roles),
        role_outcomes={role_id: role.completion.outcomes for role_id, role in roles.items()},
        branch_roles=branch_role_ids(roles),
        write_scopes=write_scopes_of(roles),
        ladder_room=ladder_room_of(roles),
    )


def _task(sprint, project, task_id: str, **fields) -> Task:
    return Task(
        id=task_id,
        sprint_id=sprint.id,
        project_id=project.id,
        title=task_id,
        task_type="docs",
        acceptance_criteria="- Works",
        created_at=now_text(),
        **fields,
    )


def _run(orch, store, project, task, visited, *, during_develop=None):
    """Lease the task and run it; agents answer at once, and record the steps they ran."""

    token = orch.leases.acquire(task, project)
    assert token is not None

    def fake_exec(**kwargs):
        step = kwargs["workflow_step"]
        visited.append((task.id, step))
        if step == "develop":
            if during_develop is not None:
                during_develop()
            return AgentExecutionResult(outcome="done", detail="ok", status="completed", events=())
        return AgentExecutionResult(outcome="approve", detail="ok", status="completed", events=())

    builtins = orch.builtin_executor.execute

    def fake_builtin(role_id, **kwargs):
        # The tests pass at once; the gate is the engine's own.
        if role_id == "_builtin:run_tests":
            return BuiltinResult(outcome="success", detail="ok")
        return builtins(role_id, **kwargs)

    with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec), \
            patch.object(orch.builtin_executor, "execute", side_effect=fake_builtin):
        return orch.run_task(project, store.get_task(task.id) or task)


# ── the engine ────────────────────────────────────────────────────────────────


def test_a_task_half_way_goes_on_through_the_definition_it_started_with(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        definitions = project_definitions(store, project.id)
        roles, development = definitions.roles, definitions.workflows["development"]
        orch = ForemanOrchestrator(store, roles=roles, workflows={"development": development})
        first = _task(sprint, project, "task-first")
        store.save_task(first)
        visited: list[tuple[str, str]] = []
        people = Mutations(store, via="cli", actor="alice")

        # A person pauses it while develop runs: it stops before its next step.
        _run(
            orch, store, project, first, visited,
            during_develop=lambda: people.pause_task(store.get_task(first.id)),
        )
        half_way = store.get_task(first.id)
        assert half_way.workflow_current_step == "test"
        instance = store.workflow_instance("task", first.id)
        assert instance is not None
        assert (instance.workflow_id, instance.definition_digest) == (
            "development", workflow_digest(development)
        )
        assert instance.chosen_by == "project" and instance.ended_at is None
        assert instance.definition_text == workflow_text(development)

        # The project's workflow is edited: a security review after the code review.
        edited = _secure_as_development(roles)
        orch.definitions.replace(roles, {"development": edited})
        people.resume_task(store.get_task(first.id))
        _run(orch, store, project, first, visited)
        # It went on through the definition it started with, to its merge approval.
        assert [step for owner, step in visited if owner == first.id] == ["develop", "review"]
        at_gate = store.get_task(first.id)
        assert "merge_approval" in {run.workflow_step for run in store.list_runs(task_id=first.id)}
        # One instance for the task, the one its first step made.
        assert store.workflow_instance("task", first.id) == instance
        kept = task_workflow(store, at_gate, roles=roles, workflows={"development": edited})
        assert dataclasses.replace(kept, source_path=development.source_path) == development

        # A task that starts afterwards gets the new one.
        second = _task(sprint, project, "task-second")
        store.save_task(second)
        _run(orch, store, project, second, visited)
        assert [step for owner, step in visited if owner == second.id] == [
            "develop", "code_review", "security_review"
        ]
        assert store.workflow_instance("task", second.id).definition_digest == workflow_digest(edited)
    finally:
        store.close()


def test_a_run_records_the_version_of_its_role_and_task_show_says_it(tmp_path: Path, database: str, capsys) -> None:
    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        definitions = project_definitions(store, project.id)
        roles, development = definitions.roles, definitions.workflows["development"]
        orch = ForemanOrchestrator(store, roles=roles, workflows={"development": development})
        task = _task(sprint, project, "task-runs")
        store.save_task(task)
        _run(orch, store, project, task, [])
        by_step = {run.workflow_step: run for run in store.list_runs(task_id=task.id)}
        assert by_step["develop"].role_digest == role_digest(roles["developer"])
        assert by_step["review"].role_digest == role_digest(roles["code_reviewer"])
        assert len(by_step["develop"].role_digest) == 64
        database = str(store.location)
    finally:
        store.close()

    capsys.readouterr()
    assert main(["task", "show", "task-runs", "--json", "--db", database]) == 0
    shown = json.loads(capsys.readouterr().out)
    digests = {run["workflow_step"]: run["role_digest"] for run in shown["runs"]}
    assert digests["develop"] == role_digest(roles["developer"])
    assert shown["task"]["workflow"]["workflow_id"] == "development"
    assert shown["task"]["workflow"]["pinned"] is True
    assert shown["task"]["workflow"]["digest"] == workflow_digest(development)
    assert shown["task"]["workflow"]["changed_since"] is False

    assert main(["task", "show", "task-runs", "--db", database]) == 0
    assert (
        f"Workflow: development (digest {workflow_digest(development)[:12]}"
        in capsys.readouterr().out
    )


def test_a_task_under_way_before_instances_were_kept_gets_one_at_its_next_step(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        definitions = project_definitions(store, project.id)
        roles, development = definitions.roles, definitions.workflows["development"]
        # Half way when the migration ran: at its review step, and no instance.
        task = _task(
            sprint, project, "task-under-way",
            status="in_progress",
            workflow_current_step="review",
            step_visit_counts={"develop": 1},
            started_at=now_text(),
        )
        store.save_task(task)
        assert store.workflow_instance("task", task.id) is None
        assert describe_task_workflow(store, task).pinned is False

        # The project's workflow as it is when its next step starts.
        orch = ForemanOrchestrator(store, roles=roles, workflows={"development": development})
        visited: list[tuple[str, str]] = []
        _run(orch, store, project, task, visited)
        assert visited == [(task.id, "review")]
        instance = store.workflow_instance("task", task.id)
        assert instance is not None and instance.definition_digest == workflow_digest(development)
    finally:
        store.close()


# ── the instance record ───────────────────────────────────────────────────────


def test_a_projects_saved_workflow_is_pinned_and_the_record_outlives_the_task(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        definitions = project_definitions(store, project.id)
        shipped = definitions.workflows["development"]
        first = _task(sprint, project, "task-a")
        store.save_task(first)
        pinned = pin_task_workflow(store, first)
        assert pinned == shipped
        assert pin_task_workflow(store, first) == shipped  # pinned once

        # The project keeps its own development workflow: its review step is capped.
        capped = dataclasses.replace(
            shipped,
            steps=tuple(
                dataclasses.replace(step, max_visits=2) if step.id == "review" else step
                for step in shipped.steps
            ),
        )
        save_workflow(store, project.id, workflow_text(capped), changed_by="alice")
        assert project_definitions(store, project.id).workflows["development"] == dataclasses.replace(
            capped, source_path=project_definitions(store, project.id).workflows["development"].source_path
        )

        # The task that started keeps the shipped one; it is told the project's changed.
        kept = task_workflow(store, first)
        assert kept.get_step("review").max_visits is None
        shown = describe_task_workflow(store, first)
        assert shown.pinned and shown.changed_since
        assert shown.digest == workflow_digest(shipped) != shown.now_digest

        # A task that starts afterwards gets the project's own.
        second = _task(sprint, project, "task-b")
        store.save_task(second)
        assert pin_task_workflow(store, second).get_step("review").max_visits == 2
        assert describe_task_workflow(store, second).changed_since is False

        # Ended with the task, going on when it is reopened.
        people = Mutations(store, via="cli", actor="alice")
        people.cancel_task(store.get_task(first.id))
        assert store.workflow_instance("task", first.id).ended_at is not None
        people.reopen_task(store.get_task(first.id))
        assert store.workflow_instance("task", first.id).ended_at is None

        # Nothing deletes an instance: not even its task's deletion with its sprint.
        store.delete_sprint(sprint.id)
        assert store.get_task(first.id) is None
        assert store.workflow_instance("task", first.id) is not None
        assert {i.owner_id for i in store.workflow_instances(project.id)} == {first.id, second.id}
    finally:
        store.close()


def test_a_workflows_text_writes_every_field_and_loads_back_the_same() -> None:
    # A field added to a workflow, a step, a route, a gate or a fallback is
    # written by ``workflow_text``, or a pinned definition would lose it.
    assert [f.name for f in dataclasses.fields(WorkflowDefinition)] == [
        "id", "name", "methodology", "steps", "transitions", "gates", "fallback", "source_path",
    ]
    assert [f.name for f in dataclasses.fields(WorkflowStep)] == [
        "id", "role", "policy", "max_visits", "freeze", "needs",
        "command", "timeout_seconds", "max_tasks", "tasks", "from_failure", "requires",
    ]
    assert [f.name for f in dataclasses.fields(TaskTemplate)] == [
        "title", "task_type", "description", "criteria", "labels", "workflow",
    ]
    assert [f.name for f in dataclasses.fields(WorkflowTransition)] == [
        "from_step", "trigger", "to_step", "carry_output", "when",
    ]
    assert [f.name for f in dataclasses.fields(WorkflowGate)] == ["trigger", "action", "message"]
    assert [f.name for f in dataclasses.fields(WorkflowFallback)] == ["action", "message"]

    shipped = load_workflow_text(
        (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8"), "development.toml"
    )
    full = dataclasses.replace(
        shipped,
        name='A "quoted" name\\',
        steps=tuple(
            dataclasses.replace(step, max_visits=3, freeze=True, needs=("db",))
            if step.id == "develop"
            else (
                dataclasses.replace(
                    step,
                    requires=(
                        MergeRequirement("tests_passed"),
                        MergeRequirement("code_review", "person_said"),
                    ),
                )
                if step.id == "merge"
                else step
            )
            for step in shipped.steps
        ),
        transitions=(
            WorkflowTransition(
                from_step="develop", trigger="completion:done", to_step="test",
                carry_output=True, when=("label:security",),
            ),
            *shipped.transitions,
        ),
        fallback=WorkflowFallback(action="block", message="No route\nat all"),
        source_path=Path("full.toml"),
    )
    assert shipped.gates and any(step.policy for step in full.steps)
    back = load_workflow_text(workflow_text(full), "full.toml")
    assert back == full
    assert workflow_digest(back) == workflow_digest(full)

    # A sprint's creating step: its cap, its templates, and a fix from a failure.
    checked = load_workflow_text(
        (WORKFLOWS_DIR / "sprint_checked.toml").read_text(encoding="utf-8"), "sprint_checked.toml"
    )
    sprint_full = dataclasses.replace(
        checked,
        steps=(
            *checked.steps,
            WorkflowStep(
                id="more", role="_builtin:create_tasks", max_tasks=4,
                tasks=(
                    TaskTemplate(
                        title='A "docs" pass', task_type="docs", description="Line one\nline two",
                        criteria="The guide says it.", labels=("docs",), workflow="development",
                    ),
                    TaskTemplate(title="Plain"),
                ),
            ),
        ),
        transitions=(
            *checked.transitions,
            WorkflowTransition(from_step="finish", trigger="completion:steer", to_step="more"),
            WorkflowTransition(from_step="more", trigger="completion:created", to_step="tasks"),
            WorkflowTransition(from_step="more", trigger="completion:capped", to_step="stuck"),
        ),
        source_path=Path("sprint_full.toml"),
    )
    back = load_workflow_text(workflow_text(sprint_full), "sprint_full.toml")
    assert back == sprint_full
    assert workflow_digest(back) == workflow_digest(sprint_full)
