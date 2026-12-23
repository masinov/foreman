"""Which stored roles and workflows keep a project from running, and why.

A definition is checked when it is saved, and can stop being usable later: a
newer Foreman checks more or no longer ships a workflow a rule names, a text
was written past the save. The engine then runs nothing for the project and
says so once (``engine/orchestrator/base.py``), instead of failing a pass or
blocking the matching tasks one by one. The status command and the
dashboard ask the same question here, so all of them name the same
definitions, and nobody has to clear anything once one is corrected.

What is checked:

- every role and workflow the project runs with loads (``layers.py``);
- the project's own workflow, each one its ``workflow_rules`` name and each
  one a To do task of the active sprint names exists and is one the project
  can use (``workflow_choice.py``);
- the active sprint's workflow does: the one it started with, or the one it
  would start with.

A task under way keeps the workflow it started with, and a task of the
backlog or of a planned sprint holds nothing up until its sprint is active.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..domain.models import Project
from ..domain.settings import SettingsError, settings_of
from ..store import ForemanStore
from .layers import ROLE, WORKFLOW, BrokenDefinition, readable_definitions
from .roles import RoleDefinition
from .sprint_workflow import SPRINT, choose_sprint_workflow, sprint_workflow
from .workflow_choice import sprint_workflow_error, workflow_use_errors
from .workflows import WorkflowDefinition, WorkflowLoadError

#: How many tasks or rules a message names before it counts the rest.
_NAMED = 3


@dataclass(frozen=True, slots=True)
class UnusableDefinition:
    """One role or workflow a project cannot run with, and why."""

    kind: str
    definition_id: str
    #: A sentence that names the definition, whose it is or what names it, and what is wrong.
    reason: str

    @property
    def key(self) -> str:
        """The same for the same definition, however its reason is worded."""

        return f"{self.kind}:{self.definition_id}"

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.definition_id, "reason": self.reason}


def unusable_message(found: Sequence[UnusableDefinition]) -> str:
    """The one message about all of them."""

    which = " and ".join(f"{item.kind} {item.definition_id!r}" for item in found)
    return (
        f"Nothing runs for this project until {which} can be used again. "
        + " ".join(item.reason for item in found)
    )


def queued_names(store: ForemanStore, project_id: str) -> tuple[str | None, dict[str, list[str]]]:
    """The active sprint and the workflows its To do tasks name, each with those tasks' keys."""

    sprint = store.get_active_sprint(project_id)
    if sprint is None:
        return None, {}
    return sprint.id, store.workflows_named_by_waiting_tasks(project_id, queued_in=sprint.id)


def project_unusable(store: ForemanStore, project: Project) -> tuple[UnusableDefinition, ...]:
    """The stored definitions that keep ``project`` from running now; empty when it can run."""

    definitions = readable_definitions(store, project.id)
    return unusable_definitions(
        store,
        project,
        roles=definitions.roles,
        workflows=definitions.workflows,
        broken=definitions.broken,
    )


def unusable_definitions(
    store: ForemanStore,
    project: Project,
    *,
    roles: Mapping[str, RoleDefinition],
    workflows: Mapping[str, WorkflowDefinition],
    broken: Sequence[BrokenDefinition] = (),
    with_sprint: bool = True,
) -> tuple[UnusableDefinition, ...]:
    """:func:`project_unusable` with the definitions a caller has read.

    ``with_sprint`` is off for an engine handed a few definitions of its
    own, whose sprints take the project's.
    """

    found = {
        (item.kind, item.definition_id): UnusableDefinition(
            item.kind, item.definition_id, _sentence(item.reason)
        )
        for item in broken
    }
    try:
        settings = settings_of(project)
    except SettingsError:
        # The settings' own error, which the engine reports where it reads them.
        return tuple(found.values())

    users: dict[str, list[str]] = {project.workflow_id or "": ["the project's workflow"]}
    rules: dict[str, list[str]] = {}
    for position, rule in enumerate(settings.workflow_rules, start=1):
        rules.setdefault(rule.workflow, []).append(str(position))
    for workflow_id, positions in rules.items():
        users.setdefault(workflow_id, []).append(_listed("workflow rule", positions))
    _, named = queued_names(store, project.id)
    for workflow_id, tasks in named.items():
        users.setdefault(workflow_id, []).append(_listed("task", tasks))
    for workflow_id, named_by in users.items():
        if (WORKFLOW, workflow_id) in found:
            continue
        who = " and ".join(named_by)
        workflow = workflows.get(workflow_id)
        if workflow is None:
            reason = f"Unknown workflow {workflow_id!r} for project {project.id!r} (named by {who})."
        else:
            errors = workflow_use_errors(store, project, workflow, settings)
            if not errors:
                continue
            reason = (
                f"Workflow {workflow_id!r} (named by {who}) cannot run for project "
                f"{project.id!r}: {' '.join(errors)}"
            )
        found[(WORKFLOW, workflow_id)] = UnusableDefinition(WORKFLOW, workflow_id, reason)

    if with_sprint and not any(kind == ROLE for kind, _ in found):
        # With a broken role the layer below stands in for it, and a sprint's
        # workflow read with that one could be blamed for the role's fault.
        of_sprint = _sprints(store, project, roles, workflows)
        if of_sprint is not None:
            found.setdefault((WORKFLOW, of_sprint.definition_id), of_sprint)
    return tuple(found.values())


def _sprints(
    store: ForemanStore,
    project: Project,
    roles: Mapping[str, RoleDefinition],
    workflows: Mapping[str, WorkflowDefinition],
) -> UnusableDefinition | None:
    """What is wrong with the active sprint's workflow, if anything."""

    sprint = store.get_active_sprint(project.id)
    if sprint is None:
        return None
    instance = store.workflow_instance(SPRINT, sprint.id)
    if instance is not None:
        try:
            sprint_workflow(store, sprint, roles=roles, workflows=workflows, project=project)
        except WorkflowLoadError as exc:
            return UnusableDefinition(WORKFLOW, instance.workflow_id, _sentence(str(exc)))
        return None
    workflow_id = choose_sprint_workflow(sprint, project).workflow_id
    refused = sprint_workflow_error(store, project, workflow_id, workflows, settings_of(project))
    if refused is None:
        return None
    return UnusableDefinition(
        WORKFLOW, workflow_id, f"Sprint {sprint.title!r} has no workflow to run through: {refused}"
    )


def _listed(what: str, names: Sequence[str]) -> str:
    shown = ", ".join(names[:_NAMED])
    more = f" and {len(names) - _NAMED} more" if len(names) > _NAMED else ""
    return f"{what}{'s' if len(names) > 1 else ''} {shown}{more}"


def _sentence(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")


__all__ = [
    "UnusableDefinition",
    "project_unusable",
    "queued_names",
    "unusable_definitions",
    "unusable_message",
]
