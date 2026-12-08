"""Whether a workflow a task or a project's rule names is one the project can use (ADR-0053 decision 1).

A task may name its workflow, and a project's ``workflow_rules`` may choose
one by a task's type and labels (``domain/workflow_rules.py``). Whatever
names it, the workflow must exist among the project's definitions (which
load only when sound: ADR-0027's checks are part of loading) and be one the
project can use: its routes name only the labels and path groups the
project names (ADR-0041) and its steps need only resources the project may
use (ADR-0051 decision 9). The project's own workflow is held to the same.

These checks run where a name is saved: a task's (``foreman backlog add
--workflow``, ``foreman task edit --workflow``, the API), a project's rules
and the settings they read, a workflow's definition saved or removed. The
engine checks the chosen workflow again when a task's instance is created,
and blocks the task with the reason if it cannot be used then.
"""

from __future__ import annotations

from collections.abc import Mapping

from ..domain.models import Project
from ..domain.settings import ProjectSettings
from ..store import ForemanStore
from .needs import workflow_need_errors
from .workflows import WorkflowDefinition


def workflow_use_errors(
    store: ForemanStore,
    project: Project,
    workflow: WorkflowDefinition,
    settings: ProjectSettings,
) -> list[str]:
    """Why ``project`` cannot run ``workflow``: names its routes or steps use that the project does not have."""

    errors = workflow.route_project_errors(labels=settings.labels, path_groups=settings.path_groups)
    errors += workflow_need_errors(store, project, workflow, settings)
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
    for position, rule in enumerate(settings.workflow_rules, start=1):
        users.setdefault(rule.workflow, []).append(f"workflow rule {position}")
    for workflow_id, tasks in store.workflows_named_by_waiting_tasks(project.id).items():
        users.setdefault(workflow_id, []).extend(f"task {name}" for name in tasks)
    return users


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


__all__ = [
    "named_workflow_error",
    "rule_errors",
    "workflow_use_errors",
    "workflows_in_use",
]
