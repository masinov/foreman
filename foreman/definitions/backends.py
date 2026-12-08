"""Which backend a task's next step needs, read from its workflow and roles.

The resident engine asks it to hold only a spent backend's steps (ADR-0051),
and the readers (``foreman engine status``, the dashboard) ask it to say
which steps wait for that backend.
"""

from __future__ import annotations

from collections.abc import Mapping

from ..domain.models import Task
from .roles import RoleDefinition
from .workflows import WorkflowDefinition

__all__ = ["next_step", "next_step_backend"]


def next_step(workflow: WorkflowDefinition, task: Task) -> str:
    """The step a task runs next: its current one, or the workflow's first."""

    return task.workflow_current_step or workflow.entry_step


def next_step_backend(
    workflow: WorkflowDefinition, roles: Mapping[str, RoleDefinition], task: Task
) -> str | None:
    """The backend the step a task would run next needs; None for a built-in.

    A task not started runs its workflow's first step. A step or role the
    definitions do not know is None too: running it raises the error that
    names it, whatever window is spent.
    """

    step = workflow.get_step(next_step(workflow, task))
    if step is None or step.role.startswith("_builtin:"):
        return None
    role = roles.get(step.role)
    return role.agent.backend if role is not None else None
