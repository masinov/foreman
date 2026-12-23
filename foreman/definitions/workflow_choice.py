"""Whether a workflow a task or a project's rule names is one the project can use (ADR-0053 decision 1).

A task may name its workflow, and a project's ``workflow_rules`` may choose
one by a task's type and labels (``domain/workflow_rules.py``). Whatever
names it, the workflow must exist among the project's definitions (which
load only when sound: ADR-0027's checks are part of loading) and be one the
project can use: its routes name only the labels and path groups the
project names (ADR-0041), its steps need only resources the project may
use (ADR-0051 decision 9), and its merge rests on passed tests (ADR-0053
decision 4) and asks for no approval that none of its gates gives. The project's own workflow is held to the same.

These checks run where a name is saved: a task's (``foreman backlog add
--workflow``, ``foreman task edit --workflow``, the API), a project's rules
and the settings they read, a workflow's definition saved or removed. The
engine checks the chosen workflow again when a task's instance is created,
and blocks the task with the reason if it cannot be used then.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

from ..domain.models import Project
from ..domain.settings import ProjectSettings
from ..store import ForemanStore
from .needs import workflow_need_errors
from .workflows import WorkflowDefinition


def owner_error(workflow: WorkflowDefinition, owner_kind: str) -> str | None:
    """Why ``workflow`` is not one an owner of ``owner_kind`` runs through, or None (ADR-0053 decision 1).

    A workflow with a tasks step or a close is a sprint's; any other is a task's.
    """

    if workflow.owner_kind == owner_kind:
        return None
    if owner_kind == "task":
        return (
            f"workflow {workflow.id!r} is a sprint's (it runs tasks or closes a sprint): "
            "a task does not run through it."
        )
    return (
        f"workflow {workflow.id!r} is a task's: a sprint runs through a workflow with a "
        "tasks step and a close."
    )


def workflow_use_errors(
    store: ForemanStore,
    project: Project,
    workflow: WorkflowDefinition,
    settings: ProjectSettings,
    *,
    owner_kind: str = "task",
) -> list[str]:
    """Why ``project`` cannot run ``workflow``: names its routes or steps use that the project does not have.

    And for whom: a task's workflow for a task, a sprint's for a sprint
    (``owner_kind``). A stored workflow with a merge that does not rest on
    passed tests, or that needs an approval no gate gives, saved before that
    was refused, is not used either.
    """

    wrong_owner = owner_error(workflow, owner_kind)
    if wrong_owner is not None:
        return [wrong_owner[0].upper() + wrong_owner[1:]]
    errors = workflow.route_project_errors(labels=settings.labels, path_groups=settings.path_groups)
    errors += workflow_need_errors(store, project, workflow, settings)
    errors += [error[0].upper() + error[1:] for error in workflow.merge_requires_errors()]
    return errors


def workflows_in_use(
    store: ForemanStore, project: Project, settings: ProjectSettings
) -> dict[str, list[str]]:
    """The workflows a project's next tasks may run through, each with what names it.

    The project's own, each rule's, and each one a task that has not started
    names. A task that has started has its workflow pinned already.
    """

    users: dict[str, list[str]] = {}
    if project.workflow_id:
        users.setdefault(project.workflow_id, []).append("the project")
    users.setdefault(settings.sprint_workflow, []).append("the project's sprints")
    for workflow_id, sprints in store.workflows_named_by_waiting_sprints(project.id).items():
        users.setdefault(workflow_id, []).extend(f"sprint {name}" for name in sprints)
    for position, rule in enumerate(settings.workflow_rules, start=1):
        users.setdefault(rule.workflow, []).append(f"workflow rule {position}")
    for workflow_id, tasks in store.workflows_named_by_waiting_tasks(project.id).items():
        users.setdefault(workflow_id, []).extend(f"task {name}" for name in tasks)
    return users


def label_steps_nowhere(
    store: ForemanStore,
    project: Project,
    settings: ProjectSettings,
    workflows: Mapping[str, WorkflowDefinition],
) -> list[tuple[str, str]]:
    """The labels and steps of ``label_needs`` whose step no workflow of the project's tasks has.

    Read against every workflow a next task may run through
    (:func:`workflows_in_use`); a sprint's is not one of them. A label the
    project does not name is refused as such, not here.
    """

    if not settings.label_needs:
        return []
    known = {
        step.id
        for workflow_id in workflows_in_use(store, project, settings)
        if (workflow := workflows.get(workflow_id)) is not None and not workflow.is_sprint_workflow
        for step in workflow.steps
    }
    return [
        (label, step_id)
        for label, by_step in settings.label_needs.items()
        if label in settings.labels
        for step_id in by_step
        if step_id not in known
    ]


def label_step_errors(
    store: ForemanStore,
    project: Project,
    settings: ProjectSettings,
    workflows: Mapping[str, WorkflowDefinition],
    *,
    already: Collection[tuple[str, str]] = (),
) -> list[str]:
    """What a change leaves in ``label_needs`` at a step no workflow of the project's tasks has.

    ``already`` is what was so before the change (:func:`label_steps_nowhere`):
    the task that named the workflow may have started or finished since, which
    is no fault of the change and stops nothing, as no task meets the step.
    """

    gone = [found for found in label_steps_nowhere(store, project, settings, workflows) if found not in already]
    if not gone:
        return []
    used = [
        workflow_id
        for workflow_id in workflows_in_use(store, project, settings)
        if workflow_id in workflows and not workflows[workflow_id].is_sprint_workflow
    ]
    return [
        f"label_needs[{label!r}] names step {step_id!r}, which no workflow the project's tasks "
        f"may run through has ({', '.join(used)})."
        for label, step_id in gone
    ]


def rule_errors(
    store: ForemanStore,
    project: Project,
    settings: ProjectSettings,
    workflows: Mapping[str, WorkflowDefinition],
) -> list[str]:
    """What is wrong with a project's ``workflow_rules`` against its labels and definitions."""

    errors: list[str] = []
    for position, rule in enumerate(settings.workflow_rules, start=1):
        where = f"workflow_rules rule {position}"
        unnamed = [label for label in rule.labels if label not in settings.labels]
        if unnamed:
            errors.append(
                f"{where} names the label {', '.join(map(repr, unnamed))}, which project "
                f"{project.id} does not name (its labels setting)."
            )
        workflow = workflows.get(rule.workflow)
        if workflow is None:
            errors.append(f"{where} names workflow {rule.workflow!r}, which does not exist.")
            continue
        for error in workflow_use_errors(store, project, workflow, settings):
            errors.append(f"{where} names workflow {rule.workflow!r}, which the project cannot use: {error}")
    return errors


def named_workflow_error(
    store: ForemanStore,
    project: Project,
    workflow_id: str,
    workflows: Mapping[str, WorkflowDefinition],
    settings: ProjectSettings,
) -> str | None:
    """Why a task of ``project`` may not name ``workflow_id``, or None when it may."""

    workflow = workflows.get(workflow_id)
    if workflow is None:
        known = ", ".join(sorted(workflows)) or "none"
        return f"There is no workflow {workflow_id!r} for project {project.id}. It has: {known}."
    errors = workflow_use_errors(store, project, workflow, settings)
    if errors:
        return f"Workflow {workflow_id!r} cannot be used by project {project.id}: {' '.join(errors)}"
    return None


def sprint_workflow_error(
    store: ForemanStore,
    project: Project,
    workflow_id: str,
    workflows: Mapping[str, WorkflowDefinition],
    settings: ProjectSettings,
) -> str | None:
    """Why a sprint of ``project`` may not run through ``workflow_id`` (the project's ``sprint_workflow``, or one a sprint names), or None."""

    workflow = workflows.get(workflow_id)
    if workflow is None:
        known = ", ".join(sorted(w for w, d in workflows.items() if d.is_sprint_workflow)) or "none"
        return (
            f"There is no workflow {workflow_id!r} for project {project.id}. "
            f"Its sprints' workflows are: {known}."
        )
    errors = workflow_use_errors(store, project, workflow, settings, owner_kind="sprint")
    errors += template_errors(store, project, workflow, workflows, settings)
    if errors:
        return f"Workflow {workflow_id!r} cannot be a sprint's of project {project.id}: {' '.join(errors)}"
    return None


def template_errors(
    store: ForemanStore,
    project: Project,
    workflow: WorkflowDefinition,
    workflows: Mapping[str, WorkflowDefinition],
    settings: ProjectSettings,
) -> list[str]:
    """What the tasks a creating step declares name that the project does not have (ADR-0053 decision 5).

    A label the project does not name, or a workflow its tasks cannot run
    through: the step would be refused when it creates the task, so the
    workflow is refused where it is chosen.
    """

    errors: list[str] = []
    for step in workflow.steps:
        for template in step.tasks:
            where = f"Step {step.id!r} declares the task {template.title!r}, which"
            unnamed = [label for label in template.labels if label not in settings.labels]
            if unnamed:
                errors.append(
                    f"{where} carries the label {', '.join(map(repr, unnamed))} that project "
                    f"{project.id} does not name (its labels setting)."
                )
            if template.workflow is not None:
                refused = named_workflow_error(store, project, template.workflow, workflows, settings)
                if refused is not None:
                    errors.append(f"{where} names a workflow it cannot run through: {refused}")
    return errors


__all__ = [
    "label_step_errors",
    "label_steps_nowhere",
    "template_errors",
    "named_workflow_error",
    "owner_error",
    "sprint_workflow_error",
    "rule_errors",
    "workflow_use_errors",
    "workflows_in_use",
]
