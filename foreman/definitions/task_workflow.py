"""A task's workflow: the definition its instance pinned (ADR-0053 decision 1).

A task keeps the workflow it started with. :func:`pin_task_workflow` is
called when a step of the task starts: the first time, it records the task's
workflow instance (``domain/workflow_instances.py``) with the definition of
the project's workflow as it is then; a task already under way when this
was built gets its instance at its next step, the same way. From then on,
:func:`task_workflow` returns the pinned definition, whatever the project's
workflow becomes.

**Every reader of a task's workflow goes through** :func:`task_workflow`:
the engine's steps, the gate steps, a step's cap, its routes, the merge's
guard, what is shown of the task. Nothing reads ``project.workflow_id`` for
a task; ``tests/test_task_workflow_reads.py`` guards it. A task with no
instance yet (one no step has started for) has the project's: that is the
one its first step will pin.

Roles are not pinned: a corrected role reaches the next step. The pinned
text is loaded with the project's roles of the moment, and a run records
which version of its role it ran with (``definitions.roles.role_digest``).
"""

from __future__ import annotations

import threading
from uuid import uuid4
from collections.abc import Mapping
from dataclasses import dataclass

from ..domain.errors import ForemanError
from ..domain.models import Project, Task, utc_now_text
from ..domain.workflow_instances import CHOSEN_BY_PROJECT, WorkflowInstance
from ..store import ForemanStore
from .roles import RoleDefinition, branch_role_ids, ladder_room_of, role_digest, write_scopes_of
from .workflows import (
    WorkflowDefinition,
    WorkflowLoadError,
    load_workflow_text,
    workflow_digest,
    workflow_text,
)

#: The owner kind of a task's instance.
TASK = "task"


class TaskWorkflowError(ForemanError):
    """A task's workflow that cannot be found: the project's names one that does not exist."""


Definitions = tuple[Mapping[str, RoleDefinition], Mapping[str, WorkflowDefinition]]


def _definitions(
    store: ForemanStore,
    project_id: str,
    roles: Mapping[str, RoleDefinition] | None,
    workflows: Mapping[str, WorkflowDefinition] | None,
) -> Definitions:
    """The definitions a caller runs with, or the project's (ADR-0024) when it has none at hand."""

    if roles is not None and workflows is not None:
        return roles, workflows
    from .layers import project_definitions

    definitions = project_definitions(store, project_id)
    return (
        roles if roles is not None else definitions.roles,
        workflows if workflows is not None else definitions.workflows,
    )


#: Pinned definitions already loaded, by their digest and the roles they were
#: loaded with. Bounded: a project has a handful of workflows' versions at once.
_LOADED: dict[tuple[str, tuple[tuple[str, str], ...]], WorkflowDefinition] = {}
_LOADED_LOCK = threading.Lock()
_LOADED_LIMIT = 64


def _load_pinned(instance: WorkflowInstance, roles: Mapping[str, RoleDefinition]) -> WorkflowDefinition:
    """The pinned text, loaded with the roles of the moment (roles are not pinned).

    Raises :class:`WorkflowLoadError` when it no longer loads with them (a
    role it names was removed, or no longer has an outcome it routes on).
    """

    key = (
        instance.definition_digest,
        tuple(sorted((role_id, role_digest(role)) for role_id, role in roles.items())),
    )
    with _LOADED_LOCK:
        found = _LOADED.get(key)
    if found is not None:
        return found
    workflow = load_workflow_text(
        instance.definition_text,
        f"workflow {instance.workflow_id!r} as task {instance.owner_id!r} started with it",
        available_role_ids=set(roles),
        role_outcomes={role_id: role.completion.outcomes for role_id, role in roles.items()},
        branch_roles=branch_role_ids(roles),
        write_scopes=write_scopes_of(roles),
        ladder_room=ladder_room_of(roles),
    )
    with _LOADED_LOCK:
        if len(_LOADED) >= _LOADED_LIMIT:
            _LOADED.clear()
        _LOADED[key] = workflow
    return workflow


def _resolve(
    instance: WorkflowInstance,
    roles: Mapping[str, RoleDefinition],
    workflows: Mapping[str, WorkflowDefinition],
) -> WorkflowDefinition:
    """The definition an instance pinned: the loaded one when it is still the same text."""

    current = workflows.get(instance.workflow_id)
    if current is not None and workflow_digest(current) == instance.definition_digest:
        return current
    return _load_pinned(instance, roles)


def _project_workflow(
    project: Project | None, workflows: Mapping[str, WorkflowDefinition]
) -> WorkflowDefinition | None:
    """The project's workflow: what a task's first step pins (only this module reads it for a task)."""

    if project is None or not project.workflow_id:
        return None
    return workflows.get(project.workflow_id)


def task_workflow(
    store: ForemanStore | None,
    task: Task,
    *,
    roles: Mapping[str, RoleDefinition] | None = None,
    workflows: Mapping[str, WorkflowDefinition] | None = None,
    project: Project | None = None,
    open_instances: Mapping[str, WorkflowInstance] | None = None,
) -> WorkflowDefinition | None:
    """The workflow ``task`` runs through: the one it started with.

    The definition its instance pinned, loaded with the roles of the moment;
    for a task no step has started for, the project's (the one its first
    step will pin). None when it has no instance and the project names no
    workflow it has. ``roles`` and ``workflows`` are the definitions the
    caller runs with (an engine's); without them the project's are loaded.

    ``open_instances`` is the project's instances that have not ended, by
    task id (``open_task_instances``), for a listing of many tasks: a task
    not done or cancelled that is not among them has none.

    Without a database (``store`` None: a guard run on its own) there is no
    instance to read, and ``roles``, ``workflows`` and ``project`` must be
    given: the task has the project's.

    Raises :class:`WorkflowLoadError` when the pinned text no longer loads
    with the project's roles, and what loading the project's definitions
    raises.
    """

    if store is None:
        if roles is None or workflows is None or project is None:
            raise ValueError("Without a database, give the definitions and the project.")
        return _project_workflow(project, workflows)
    if open_instances is not None and (
        task.id in open_instances or task.status not in ("done", "cancelled")
    ):
        instance = open_instances.get(task.id)
    else:
        instance = store.workflow_instance(TASK, task.id)
    roles, workflows = _definitions(store, task.project_id, roles, workflows)
    if instance is not None:
        return _resolve(instance, roles, workflows)
    if project is None or project.id != task.project_id:
        project = store.get_project(task.project_id)
    return _project_workflow(project, workflows)


def open_task_instances(store: ForemanStore, project_id: str) -> dict[str, WorkflowInstance]:
    """The instances of a project's tasks that have not ended, by task id: one read for a listing."""

    return {
        instance.owner_id: instance
        for instance in store.workflow_instances(project_id, open_only=True)
        if instance.owner_kind == TASK
    }


def pin_task_workflow(
    store: ForemanStore,
    task: Task,
    *,
    roles: Mapping[str, RoleDefinition] | None = None,
    workflows: Mapping[str, WorkflowDefinition] | None = None,
    project: Project | None = None,
) -> WorkflowDefinition:
    """The workflow of a task whose step starts now: pinned the first time.

    A task without an instance gets one: the project's workflow as it is
    now, chosen as the project's. A task that has one keeps it.

    Raises :class:`TaskWorkflowError` when the task has no instance and the
    project's workflow does not exist, and :class:`WorkflowLoadError` as
    :func:`task_workflow` does.
    """

    instance = store.workflow_instance(TASK, task.id)
    roles, workflows = _definitions(store, task.project_id, roles, workflows)
    if instance is not None:
        return _resolve(instance, roles, workflows)
    if project is None or project.id != task.project_id:
        project = store.get_project(task.project_id)
    workflow = _project_workflow(project, workflows)
    if workflow is None:
        named = project.workflow_id if project is not None else None
        raise TaskWorkflowError(
            f"Unknown workflow {named!r} for project {task.project_id!r}: task "
            f"{task.task_key or task.id} has no workflow to start with."
        )
    text = workflow_text(workflow)
    instance = store.start_workflow_instance(
        WorkflowInstance(
            id=f"wfi-{uuid4().hex[:12]}",
            owner_kind=TASK,
            owner_id=task.id,
            project_id=task.project_id,
            workflow_id=workflow.id,
            definition_text=text,
            definition_digest=workflow_digest(workflow),
            chosen_by=CHOSEN_BY_PROJECT,
            started_at=utc_now_text(),
        )
    )
    return _resolve(instance, roles, workflows)


@dataclass(frozen=True, slots=True)
class TaskWorkflowShown:
    """What a reader is shown of a task's workflow."""

    workflow_id: str | None
    digest: str | None
    #: Whether the task has its instance (its first step started).
    pinned: bool
    instance: WorkflowInstance | None
    #: The project's workflow now, and whether it differs from the task's
    #: (None when the project's cannot be read: its definitions do not load,
    #: or it names a workflow they do not have).
    project_workflow_id: str | None
    project_digest: str | None
    project_changed: bool | None

    def as_dict(self) -> dict[str, object]:
        return {
            "workflow_id": self.workflow_id,
            "digest": self.digest,
            "pinned": self.pinned,
            "chosen_by": self.instance.chosen_by if self.instance is not None else None,
            "started_at": self.instance.started_at if self.instance is not None else None,
            "ended_at": self.instance.ended_at if self.instance is not None else None,
            "project_workflow_id": self.project_workflow_id,
            "project_digest": self.project_digest,
            "project_changed": self.project_changed,
        }


def describe_task_workflow(store: ForemanStore, task: Task) -> TaskWorkflowShown:
    """Which workflow a task runs through, its digest, and whether the project's has changed since.

    Never raises: a project whose definitions do not load shows the task's
    instance and no project's digest.
    """

    instance = store.workflow_instance(TASK, task.id)
    project = store.get_project(task.project_id)
    try:
        _, workflows = _definitions(store, task.project_id, None, None)
        current = _project_workflow(project, workflows)
    except Exception:  # noqa: BLE001 - a broken definition must not hide the task
        current = None
    project_id = project.workflow_id if project is not None else None
    project_digest = workflow_digest(current) if current is not None else None
    if instance is None:
        return TaskWorkflowShown(
            workflow_id=project_id,
            digest=project_digest,
            pinned=False,
            instance=None,
            project_workflow_id=project_id,
            project_digest=project_digest,
            project_changed=False,
        )
    return TaskWorkflowShown(
        workflow_id=instance.workflow_id,
        digest=instance.definition_digest,
        pinned=True,
        instance=instance,
        project_workflow_id=project_id,
        project_digest=project_digest,
        project_changed=(
            None
            if project_digest is None
            else project_id != instance.workflow_id or project_digest != instance.definition_digest
        ),
    )


__all__ = [
    "TASK",
    "TaskWorkflowError",
    "TaskWorkflowShown",
    "WorkflowLoadError",
    "describe_task_workflow",
    "open_task_instances",
    "pin_task_workflow",
    "task_workflow",
]
