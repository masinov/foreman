"""A person's label edit reaches the next route (FOR-151).

Labels are one of the fields a person edits through task edit and the API;
the engine refreshes them between steps like the others.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from foreman.definitions.layers import project_definitions
from foreman.definitions.workflows import WorkflowDefinition, WorkflowStep, WorkflowTransition
from foreman.domain.models import Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.engine.task_writes import TaskWrites
from foreman.mutations import Mutations
from foreman.mutations.tasks import TASK_EDIT_FIELDS

from resume_support import make_store_project, now_text


def test_adopt_operator_changes_picks_up_label_edits(tmp_path: Path, database: str) -> None:
    """Labels edited by a person while a task runs must be adopted between steps
    so label-based workflow routes see the updated labels."""
    store, project, sprint, _ = make_store_project(
        tmp_path,
        database,
        settings={"labels": {"security": "needs security review", "hotfix": "urgent"}},
    )
    try:
        task = Task(
            id="task-1",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Implement feature",
            status="in_progress",
            labels=[],
            created_at=now_text(),
        )
        store.save_task(task)
        in_memory = store.get_task(task.id)
        assert in_memory is not None and in_memory.labels == []

        # Person adds the 'security' label while the task is running.
        Mutations(store, via="api", actor="alice").edit_task(
            store.get_task(task.id), {"labels": ["security"]}
        )

        TaskWrites(store).adopt_operator_changes(in_memory)
        assert in_memory.labels == ["security"]
    finally:
        store.close()


def test_label_added_mid_workflow_takes_security_route(tmp_path: Path, database: str) -> None:
    """End-to-end: adding label 'security' during develop must route to security_review."""
    store, project, sprint, _ = make_store_project(
        tmp_path,
        database,
        settings={"labels": {"security": "needs security review"}},
    )
    try:
        defs = project_definitions(store, project.id)
        wf = WorkflowDefinition(
            id="label-route",
            name="Label route",
            methodology="development",
            steps=(
                WorkflowStep(id="develop", role="developer"),
                WorkflowStep(id="route", role="_builtin:route"),
                WorkflowStep(id="security_review", role="security_reviewer"),
                WorkflowStep(id="done", role="_builtin:mark_done"),
            ),
            transitions=(
                WorkflowTransition(from_step="develop", trigger="completion:done", to_step="route"),
                WorkflowTransition(
                    from_step="route", trigger="completion:go", to_step="security_review", when=("label:security",)
                ),
                WorkflowTransition(from_step="route", trigger="completion:go", to_step="done"),
                WorkflowTransition(from_step="security_review", trigger="completion:approve", to_step="done"),
            ),
            gates=(),
            fallback=None,
            source_path=Path("label-route.toml"),
        )
        task = Task(
            id="task-label-e2e",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Feature gaining security label mid-run",
            status="todo",
            acceptance_criteria="- Works",
            labels=[],
            created_at=now_text(),
        )
        store.save_task(task)
        visited: list[str] = []

        def fake_exec(**kwargs):
            step = kwargs["workflow_step"]
            visited.append(step)
            if step == "develop":
                # Person edits the task to add 'security' while develop is running.
                Mutations(store, via="api", actor="alice").edit_task(
                    store.get_task(task.id), {"labels": ["security"]}
                )
                return AgentExecutionResult(outcome="done", detail="done", status="completed", events=())
            return AgentExecutionResult(outcome="approve", detail="ok", status="completed", events=())

        orch = ForemanOrchestrator(store, roles=defs.roles, workflows={"label-route": wf})
        project.workflow_id = wf.id  # the task's first step pins it (ADR-0053)
        store.save_project(project)
        token = orch.leases.acquire(task, project)
        assert token is not None
        with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec):
            orch.run_task(project, task)

        assert "security_review" in visited, f"security_review was skipped! visited={visited}"
    finally:
        store.close()


def test_every_field_a_person_can_edit_is_adopted_between_steps(tmp_path: Path, database: str) -> None:
    """The list the engine refreshes covers every field of TASK_EDIT_FIELDS."""

    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        task = Task(
            id="task-edit",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Edited",
            status="in_progress",
            created_at=now_text(),
        )
        store.save_task(task)
        stale = store.get_task(task.id)
        assert stale is not None
        fresh = store.get_task(task.id)
        assert fresh is not None
        # A value different from the stale copy's, for every editable field.
        edits = {
            "title": "A new title",
            "task_type": "fix",
            "acceptance_criteria": "- A new criterion",
            "rests_on": [],
            "labels": ["security"],
            "description": "A new description",
            "priority": 7,
            "depends_on_task_ids": ["task-other"],
            "executor_overrides": {"develop": {"model": "x"}},
            "workflow": "development_secure",
        }
        assert set(edits) == set(TASK_EDIT_FIELDS), "a new editable field needs a value here"
        # An edit field and the task's attribute it sets, where they differ.
        attribute = {"workflow": "named_workflow"}
        for name, value in edits.items():
            setattr(fresh, attribute.get(name, name), value)
        store.save_task(fresh)
        # The name a task gives its workflow is written apart from the task's save.
        store.set_task_named_workflow(fresh.id, fresh.named_workflow)

        TaskWrites(store).adopt_operator_changes(stale)

        for name, value in edits.items():
            assert getattr(stale, attribute.get(name, name)) == value, f"{name} was not adopted between steps"
    finally:
        store.close()
