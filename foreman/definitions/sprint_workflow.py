"""A sprint's workflow: the definition its instance pinned (ADR-0053 decision 1).

A sprint runs through a workflow as a task does: one with a tasks step
(``_builtin:run_tasks``) and a close (``_builtin:close_sprint``), and
between them, in the shipped ``sprint_default``, the decision to finish (a
gate under ``sprint_completion``). **Which workflow:** the one the sprint
names, else the project's ``sprint_workflow`` (``sprint_default`` unless the
project sets another). It must be a sprint's workflow among the project's
definitions (``definitions/workflow_choice.py`` ``sprint_workflow_error``).

The definition is pinned in the sprint's instance when the sprint is
activated (:func:`pin_sprint_workflow`), and a later edit of the project's
workflow, or of its setting, does not reach it: :func:`sprint_workflow`
returns the pinned one. A sprint that was active before sprints ran through
a workflow gets its instance on the engine's next pass, the same way.
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import uuid4

from ..domain.errors import ForemanError
from ..domain.models import Project, Sprint, utc_now_text
from ..domain.settings import SettingsError, settings_of
from ..domain.workflow_instances import WorkflowInstance
from ..domain.workflow_rules import CHOSEN_BY_PROJECT, CHOSEN_BY_SPRINT, WorkflowChoice
from ..store import ForemanStore
from .roles import RoleDefinition
from .task_workflow import _definitions, _resolve
from .workflow_choice import sprint_workflow_error
from .workflows import WorkflowDefinition, workflow_digest, workflow_text

#: The owner kind of a sprint's instance.
SPRINT = "sprint"


class SprintWorkflowError(ForemanError):
    """A sprint's workflow that cannot be found or used."""


def choose_sprint_workflow(sprint: Sprint, project: Project) -> WorkflowChoice:
    """Which workflow ``sprint`` gets if its instance is created now: the one it names, else the project's."""

    if sprint.named_workflow:
        return WorkflowChoice(workflow_id=sprint.named_workflow, chosen_by=CHOSEN_BY_SPRINT)
    try:
        workflow_id = settings_of(project).sprint_workflow
    except SettingsError as exc:
        raise SprintWorkflowError(
            f"Project {project.id!r}: its settings are not valid, so the workflow of sprint "
            f"{sprint.title!r} cannot be chosen: {exc}"
        ) from exc
    return WorkflowChoice(workflow_id=workflow_id, chosen_by=CHOSEN_BY_PROJECT)


def sprint_workflow(
    store: ForemanStore,
    sprint: Sprint,
    *,
    roles: Mapping[str, RoleDefinition] | None = None,
    workflows: Mapping[str, WorkflowDefinition] | None = None,
    project: Project | None = None,
) -> WorkflowDefinition | None:
    """The workflow ``sprint`` runs through: the pinned one, else the one that would be chosen now.

    None when it has no instance and the one chosen is not among the definitions.
    """

    roles, workflows = _definitions(store, sprint.project_id, roles, workflows)
    instance = store.workflow_instance(SPRINT, sprint.id)
    if instance is not None:
        return _resolve(instance, roles, workflows)
    project = project if project is not None and project.id == sprint.project_id else store.get_project(sprint.project_id)
    if project is None:
        return None
    choice = choose_sprint_workflow(sprint, project)
    return workflows.get(choice.workflow_id)


def pin_sprint_workflow(
    store: ForemanStore,
    sprint: Sprint,
    project: Project,
    *,
    roles: Mapping[str, RoleDefinition] | None = None,
    workflows: Mapping[str, WorkflowDefinition] | None = None,
) -> tuple[WorkflowInstance, WorkflowDefinition]:
    """The sprint's instance and its definition: recorded now, with the definition as it is, if it has none.

    Raises :class:`SprintWorkflowError` when the workflow chosen does not
    exist, is not a sprint's, or the project cannot use it.
    """

    roles, workflows = _definitions(store, sprint.project_id, roles, workflows)
    instance = store.workflow_instance(SPRINT, sprint.id)
    if instance is None:
        choice = choose_sprint_workflow(sprint, project)
        refused = sprint_workflow_error(store, project, choice.workflow_id, workflows, settings_of(project))
        if refused is not None:
            raise SprintWorkflowError(
                f"Sprint {sprint.title!r} has no workflow to run through ({choice.describe()}): {refused}"
            )
        workflow = workflows[choice.workflow_id]
        instance = store.start_workflow_instance(
            WorkflowInstance(
                id=f"wfi-{uuid4().hex[:12]}",
                owner_kind=SPRINT,
                owner_id=sprint.id,
                project_id=project.id,
                workflow_id=workflow.id,
                definition_text=workflow_text(workflow),
                definition_digest=workflow_digest(workflow),
                chosen_by=choice.chosen_by,
                started_at=utc_now_text(),
            )
        )
    return instance, _resolve(instance, roles, workflows)


def sprint_workflow_shown(store: ForemanStore, sprint: Sprint, project: Project | None = None) -> dict[str, object] | None:
    """What a reader is shown of a sprint's workflow: which, how it was chosen, and the step it is at.

    For a sprint not activated yet (no instance), the workflow that would be
    pinned now, with ``pinned`` false and no step. None for the backlog.
    """

    if sprint.is_backlog:
        return None
    place = store.sprint_place(sprint.id)
    if place is not None:
        instance = place.instance
        return {
            "workflow_id": instance.workflow_id,
            "pinned": True,
            "chosen_by": instance.chosen_by,
            "how_chosen": instance.describe_choice(),
            "digest": instance.definition_digest,
            "instance_id": instance.id,
            "step": place.workflow_current_step,
            "visits": dict(place.step_visit_numbers),
            "named": sprint.named_workflow,
        }
    project = project if project is not None else store.get_project(sprint.project_id)
    try:
        choice = choose_sprint_workflow(sprint, project) if project is not None else None
    except SprintWorkflowError:
        choice = None
    return {
        "workflow_id": choice.workflow_id if choice is not None else None,
        "pinned": False,
        "chosen_by": choice.chosen_by if choice is not None else None,
        "how_chosen": choice.describe() if choice is not None else None,
        "digest": None,
        "instance_id": None,
        "step": None,
        "visits": {},
        "named": sprint.named_workflow,
    }


__all__ = [
    "SPRINT",
    "sprint_workflow_shown",
    "SprintWorkflowError",
    "choose_sprint_workflow",
    "pin_sprint_workflow",
    "sprint_workflow",
]
