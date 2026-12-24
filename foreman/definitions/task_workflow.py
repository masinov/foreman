"""A task's workflow: the definition its instance pinned (ADR-0053 decision 1).

A task keeps the workflow it started with. :func:`pin_task_workflow` is
called when a step of the task starts: the first time, it records the task's
workflow instance (``domain/workflow_instances.py``) with the definition of
its workflow as it is then; a task already under way when this was built
gets its instance at its next step, the same way. From then on,
:func:`task_workflow` returns the pinned definition, whatever the project's
workflow becomes.

**Which workflow** (``domain/workflow_rules.py``): the one the task names,
else the first of the project's ``workflow_rules`` that matches its type and
labels, else the project's. The instance records which chose, and for a
rule its position and its text. The chosen workflow must still be one the
project can use when the instance is created
(``definitions/workflow_choice.py``); if it is not, the step does not start
and the engine blocks the task with the reason.

**Every reader of a task's workflow goes through** :func:`task_workflow`:
the engine's steps, the gate steps, a step's cap, its routes, the merge's
guard, what is shown of the task. Nothing reads ``project.workflow_id`` for
a task; ``tests/test_task_workflow_reads.py`` guards it. A task with no
instance yet (one no step has started for) has the one that would be chosen
now: that is the one its first step will pin, unless the task, its labels or
the project's rules change before.

Roles are not pinned: a corrected role reaches the next step, within an
engine's pass too (``OrchestratorBase.refresh_definitions``). The pinned
text is loaded with the project's roles of the moment, and a run records
which version of its role it ran with (``definitions.roles.role_digest``).
"""

from __future__ import annotations

import threading
from uuid import uuid4
from collections.abc import Mapping
from dataclasses import dataclass

from ..domain.blocks import RESUMING_KINDS
from ..domain.errors import ForemanError
from ..domain.models import Project, Task, utc_now_text
from ..domain.settings import SettingsError, settings_of
from ..domain.workflow_instances import WorkflowInstance
from ..domain.workflow_rules import CHOSEN_BY_PROJECT, WorkflowChoice, choose_workflow
from ..store import ForemanStore
from ..store.workflow_instances import NamedWorkflowChanged
from .workflow_choice import workflow_use_errors
from .roles import RoleDefinition, branch_role_ids, ladder_room_of, role_digest, write_scopes_of
from .workflows import (
    WorkflowDefinition,
    WorkflowLoadError,
    WorkflowStep,
    load_workflow_text,
    workflow_digest,
    workflow_text,
)

#: The owner kind of a task's instance.
TASK = "task"


class TaskWorkflowError(ForemanError):
    """A task's workflow that cannot be found or used: the one chosen does not exist, or the project cannot run it."""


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
        f"workflow {instance.workflow_id!r} as {instance.owner_kind} {instance.owner_id!r} started with it",
        available_role_ids=set(roles),
        role_outcomes={role_id: role.completion.outcomes for role_id, role in roles.items()},
        branch_roles=branch_role_ids(roles),
        write_scopes=write_scopes_of(roles),
        ladder_room=ladder_room_of(roles),
        roles=roles,
        kept=True,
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


def choose_task_workflow(task: Task, project: Project | None) -> WorkflowChoice | None:
    """Which workflow ``task`` would get if its instance were created now, and what chose it.

    The one it names, else the first matching rule's, else the project's
    (only this module reads the project's workflow for a task). None when
    the task's project is gone or names no workflow and nothing else
    chooses one. Raises :class:`TaskWorkflowError` when the project's
    settings do not validate.
    """

    if project is None:
        return None
    try:
        rules = settings_of(project).workflow_rules
    except SettingsError as exc:
        raise TaskWorkflowError(
            f"Project {project.id!r}: its settings are not valid, so the workflow of task "
            f"{task.task_key or task.id} cannot be chosen: {exc}"
        ) from exc
    choice = choose_workflow(
        named=task.named_workflow,
        task_type=task.task_type,
        labels=task.labels,
        rules=rules,
        project_workflow_id=project.workflow_id or "",
    )
    return choice if choice.workflow_id else None


def _chosen_workflow(
    task: Task, project: Project | None, workflows: Mapping[str, WorkflowDefinition]
) -> WorkflowDefinition | None:
    """The definition of the workflow ``task`` would get now; None when it has none."""

    choice = choose_task_workflow(task, project)
    return workflows.get(choice.workflow_id) if choice is not None else None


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
    for a task no step has started for, the one that would be chosen now
    (the one its first step will pin, :func:`choose_task_workflow`). None
    when it has no instance and the workflow chosen is not among the
    definitions. ``roles`` and ``workflows`` are the definitions the
    caller runs with (an engine's); without them the project's are loaded.

    ``open_instances`` is the project's instances that have not ended, by
    task id (``open_task_instances``), for a listing of many tasks: a task
    not done or cancelled that is not among them has none.

    Without a database (``store`` None: a guard run on its own) there is no
    instance to read, and ``roles``, ``workflows`` and ``project`` must be
    given: the task has the one chosen now.

    Raises :class:`WorkflowLoadError` when the pinned text no longer loads
    with the project's roles, and what loading the project's definitions
    raises.
    """

    if store is None:
        if roles is None or workflows is None or project is None:
            raise ValueError("Without a database, give the definitions and the project.")
        return _chosen_workflow(task, project, workflows)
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
    return _chosen_workflow(task, project, workflows)


def open_task_instances(store: ForemanStore, project_id: str) -> dict[str, WorkflowInstance]:
    """The instances of a project's tasks that have not ended, by task id: one read for a listing."""

    return {
        instance.owner_id: instance
        for instance in store.workflow_instances(project_id, open_only=True)
        if instance.owner_kind == TASK
    }


@dataclass(frozen=True, slots=True)
class StartedTask:
    """An unfinished task that has its instance, and the steps of its pinned workflow it may still run."""

    task: Task
    #: The id of the workflow its instance pinned.
    pinned_workflow: str
    steps: tuple[WorkflowStep, ...]


def started_tasks(store: ForemanStore, project_id: str) -> list[StartedTask]:
    """The project's unfinished tasks that have started, each with its steps still ahead.

    The pinned text is read without the project's roles: a role changed or
    removed since says nothing about which steps there are. A text that does
    not load even so is left out: its task runs no step.
    """

    found: list[StartedTask] = []
    for task_id, instance in open_task_instances(store, project_id).items():
        task = store.get_task(task_id)
        if task is None or task.status in ("done", "cancelled"):
            continue
        try:
            workflow = load_workflow_text(
                instance.definition_text, f"workflow {instance.workflow_id!r}", kept=True
            )
        except WorkflowLoadError:
            continue
        found.append(StartedTask(task, instance.workflow_id, _steps_ahead(task, workflow)))
    return found


def _steps_ahead(task: Task, workflow: WorkflowDefinition) -> tuple[WorkflowStep, ...]:
    """The step the task is at, or goes on at once unblocked, and every one that can follow it."""

    block = task.block
    if task.status != "blocked" or (block is not None and block.kind in ("gate", "question")):
        return workflow.steps_from(task.workflow_current_step)
    if block is not None and block.kind == "route_unreadable" and block.step:
        # The step finished: Unblock chooses its route again.
        after = {
            step.id
            for route in workflow.transitions
            if route.from_step == block.step
            for step in workflow.steps_from(route.to_step)
        }
        return tuple(step for step in workflow.steps if step.id in after)
    if block is not None and block.kind in RESUMING_KINDS:
        return workflow.steps_from(block.resume_at or block.step)
    # Any other block, or one from before blocks were recorded, starts the workflow over.
    return workflow.steps_from(None)


def pin_task_workflow(
    store: ForemanStore,
    task: Task,
    *,
    roles: Mapping[str, RoleDefinition] | None = None,
    workflows: Mapping[str, WorkflowDefinition] | None = None,
    project: Project | None = None,
) -> WorkflowDefinition:
    """The workflow of a task whose step starts now: chosen and pinned the first time.

    A task without an instance gets one: the workflow it names, else the
    first matching rule's, else the project's, as it is now, with what
    chose it. A task that has one keeps it.

    Raises :class:`TaskWorkflowError` when the task has no instance and the
    workflow chosen does not exist or the project cannot use it, and
    :class:`WorkflowLoadError` as :func:`task_workflow` does.
    """

    instance = store.workflow_instance(TASK, task.id)
    roles, workflows = _definitions(store, task.project_id, roles, workflows)
    if instance is not None:
        return _resolve(instance, roles, workflows)
    if project is None or project.id != task.project_id:
        project = store.get_project(task.project_id)
    # A person may change the task's name for its workflow until the
    # instance is written; the write refuses a choice made on a name that
    # has changed since, and it is made again.
    for _ in range(3):
        try:
            return _start_instance(store, task, project, roles, workflows)
        except NamedWorkflowChanged:
            task = store.get_task(task.id) or task
    return _start_instance(store, task, project, roles, workflows)


def _start_instance(
    store: ForemanStore,
    task: Task,
    project: Project | None,
    roles: Mapping[str, RoleDefinition],
    workflows: Mapping[str, WorkflowDefinition],
) -> WorkflowDefinition:
    """Choose ``task``'s workflow and record its instance; return the definition that stands."""

    name = task.task_key or task.id
    choice = choose_task_workflow(task, project)
    if choice is None or project is None:
        named = project.workflow_id if project is not None else None
        raise TaskWorkflowError(
            f"Unknown workflow {named!r} for project {task.project_id!r}: task "
            f"{name} has no workflow to start with."
        )
    workflow = workflows.get(choice.workflow_id)
    if workflow is None:
        raise TaskWorkflowError(
            f"Unknown workflow {choice.workflow_id!r} for project {task.project_id!r} "
            f"({choice.describe()}): task {name} has no workflow to start with."
        )
    errors = workflow_use_errors(store, project, workflow, settings_of(project))
    if errors:
        raise TaskWorkflowError(
            f"Workflow {workflow.id!r} ({choice.describe()}) cannot run for project "
            f"{project.id!r}, so task {name} does not start: {' '.join(errors)}"
        )
    instance = store.start_workflow_instance(
        WorkflowInstance(
            id=f"wfi-{uuid4().hex[:12]}",
            owner_kind=TASK,
            owner_id=task.id,
            project_id=task.project_id,
            workflow_id=workflow.id,
            definition_text=workflow_text(workflow),
            definition_digest=workflow_digest(workflow),
            chosen_by=choice.chosen_by,
            started_at=utc_now_text(),
            rule_position=choice.rule_position,
            rule_text=choice.rule_text,
        ),
        named=task.named_workflow,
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
    #: What chose it: the instance's record, or for a task not started what
    #: would choose now (None when nothing can be chosen).
    choice: WorkflowChoice | None
    #: The workflow the task names, if it names one.
    named_workflow: str | None
    #: What the same source gives now, and whether it differs from the
    #: task's: the project's workflow now for a task given the project's, the
    #: same workflow's definition now for one the task or a rule named (None
    #: when it cannot be read: the definitions do not load, or no longer
    #: have it).
    now_workflow_id: str | None
    now_digest: str | None
    changed_since: bool | None

    def as_dict(self) -> dict[str, object]:
        return {
            "workflow_id": self.workflow_id,
            "digest": self.digest,
            "pinned": self.pinned,
            "named_workflow": self.named_workflow,
            "chosen_by": self.choice.chosen_by if self.choice is not None else None,
            "rule_position": self.choice.rule_position if self.choice is not None else None,
            "rule_text": self.choice.rule_text if self.choice is not None else None,
            "chosen": self.choice.describe() if self.choice is not None else None,
            "started_at": self.instance.started_at if self.instance is not None else None,
            "ended_at": self.instance.ended_at if self.instance is not None else None,
            "now_workflow_id": self.now_workflow_id,
            "now_digest": self.now_digest,
            "changed_since": self.changed_since,
        }


def describe_task_workflow(store: ForemanStore, task: Task) -> TaskWorkflowShown:
    """Which workflow a task runs through, what chose it, its digest, and whether its source has changed since.

    Never raises: a project whose definitions or settings do not load shows
    the task's instance, and nothing of what its source gives now.
    """

    instance = store.workflow_instance(TASK, task.id)
    project = store.get_project(task.project_id)
    try:
        _, workflows = _definitions(store, task.project_id, None, None)
    except Exception:  # noqa: BLE001 - a broken definition must not hide the task
        workflows = {}

    def digest_of(workflow_id: str | None) -> str | None:
        found = workflows.get(workflow_id) if workflow_id else None
        return workflow_digest(found) if found is not None else None

    if instance is None:
        try:
            choice = choose_task_workflow(task, project)
        except TaskWorkflowError:
            choice = None
        workflow_id = choice.workflow_id if choice is not None else None
        digest = digest_of(workflow_id)
        return TaskWorkflowShown(
            workflow_id=workflow_id,
            digest=digest,
            pinned=False,
            instance=None,
            choice=choice,
            named_workflow=task.named_workflow,
            now_workflow_id=workflow_id,
            now_digest=digest,
            changed_since=False,
        )
    choice = instance.choice()
    if choice.chosen_by == CHOSEN_BY_PROJECT:
        now_id = project.workflow_id if project is not None else None
    else:
        now_id = instance.workflow_id
    now_digest = digest_of(now_id)
    return TaskWorkflowShown(
        workflow_id=instance.workflow_id,
        digest=instance.definition_digest,
        pinned=True,
        instance=instance,
        choice=choice,
        named_workflow=task.named_workflow,
        now_workflow_id=now_id,
        now_digest=now_digest,
        changed_since=(
            None
            if now_digest is None
            else now_id != instance.workflow_id or now_digest != instance.definition_digest
        ),
    )


__all__ = [
    "TASK",
    "StartedTask",
    "TaskWorkflowError",
    "TaskWorkflowShown",
    "WorkflowLoadError",
    "choose_task_workflow",
    "describe_task_workflow",
    "open_task_instances",
    "pin_task_workflow",
    "started_tasks",
    "task_workflow",
]
