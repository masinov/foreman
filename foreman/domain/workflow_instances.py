"""A workflow instance: one owner going through one definition (ADR-0053 decision 1).

A task keeps the workflow it started with. When its first step starts, the
engine pins the definition of its workflow as it is then: the text and its
digest, which workflow it is and how it was chosen. Every later step of the
task, and every reader of its workflow, reads that definition
(``definitions/task_workflow.py``), whatever the project's becomes. An
instance is kept for good: nothing deletes one, not even the task's own
deletion, so the record of what a task ran through outlives it.

A task's workflow is chosen when its instance is created: the one it
names, else the first of the project's ``workflow_rules`` that matches it,
else the project's; the instance records which chose, and for a rule its
position and text. A sprint owns one too (``owner_kind`` ``sprint``,
FOR-279): pinned when the sprint is activated, from the sprint's own
workflow or the project's ``sprint_workflow``; its runs, events and
workers' steps belong to the instance and have no task (FOR-278). A
sprint's place in its workflow is on its instance (:class:`SprintPlace`);
a task's (its step and its visits) stays on the task until it moves here
("one mechanism in the end").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .workflow_rules import (
    CHOSEN_BY,
    CHOSEN_BY_PROJECT,
    CHOSEN_BY_RULE,
    CHOSEN_BY_TASK,
    WorkflowChoice,
)

#: Who may own an instance.
OWNER_KINDS: tuple[str, ...] = ("task", "sprint")

#: How an instance's workflow was chosen (``domain/workflow_rules.py``): the
#: task named it, a project's rule chose it, or it is the project's.
__all__ = [
    "CHOSEN_BY",
    "CHOSEN_BY_PROJECT",
    "CHOSEN_BY_RULE",
    "CHOSEN_BY_TASK",
    "OWNER_KINDS",
    "SprintPlace",
    "WorkflowInstance",
]


@dataclass(frozen=True, slots=True)
class WorkflowInstance:
    """One owner's pinned workflow."""

    id: str
    owner_kind: str
    owner_id: str
    project_id: str
    workflow_id: str
    #: The workflow's TOML text as it was resolved when the instance started.
    definition_text: str
    #: The SHA-256 of ``definition_text``.
    definition_digest: str
    #: How the workflow was chosen (``CHOSEN_BY``).
    chosen_by: str
    started_at: str
    #: When its owner ended (a task done or cancelled); None while it goes on.
    ended_at: str | None = None
    #: For a workflow a project's rule chose: the rule's position in
    #: ``workflow_rules`` (from 1) and its text, as they were then.
    rule_position: int | None = None
    rule_text: str | None = None

    def describe_choice(self) -> str:
        """How its workflow was chosen, for a person."""

        return self.choice().describe()

    def choice(self) -> WorkflowChoice:
        """What chose its workflow, as it was recorded."""

        return WorkflowChoice(
            workflow_id=self.workflow_id,
            chosen_by=self.chosen_by,
            rule_position=self.rule_position,
            rule_text=self.rule_text,
        )

    def as_dict(self) -> dict[str, object]:
        """What a reader is shown of it (the text is long: it is left out)."""

        return {
            "id": self.id,
            "owner_kind": self.owner_kind,
            "owner_id": self.owner_id,
            "workflow_id": self.workflow_id,
            "digest": self.definition_digest,
            "chosen_by": self.chosen_by,
            "rule_position": self.rule_position,
            "rule_text": self.rule_text,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }


@dataclass(slots=True)
class SprintPlace:
    """Where a sprint's instance is in its workflow: its step and its visits (ADR-0053 decision 1).

    Kept on the instance's record (``workflow_instances.current_step`` and
    ``step_visit_numbers``), not on the sprint: the place the ADR's "one
    mechanism in the end" moves a task's to. It is moved only by
    ``domain/transitions.py`` ``move_task``, the function that moves a task,
    which queues the move on ``pending_moves``; the store writes the step,
    the visits, the moves and the facts queued on ``pending_facts`` in one
    transaction, and only if the step is still the one read
    (``read_step``): two writers (an engine's pass and a person's answer)
    never both move the sprint from the same step.
    """

    instance: WorkflowInstance
    sprint_id: str
    project_id: str
    workflow_current_step: str | None = None
    #: The number of each step's latest visit: one more each time the
    #: sprint enters the step, never given back.
    step_visit_numbers: dict[str, int] = field(default_factory=dict)
    #: The step as it was read from the store; the write is refused if another moved it since.
    read_step: str | None = None
    pending_moves: list[Any] = field(default_factory=list)
    pending_facts: list[Any] = field(default_factory=list)

    @property
    def owner_kind(self) -> str:
        return "sprint"

    @property
    def owner_id(self) -> str:
        return self.sprint_id

    @property
    def instance_id(self) -> str:
        return self.instance.id

    def visit_number(self, step: str | None) -> int | None:
        """The number of ``step``'s latest visit, or None before its first."""

        number = self.step_visit_numbers.get(step) if step else None
        return int(number) if number else None

    def enter(self, step: str | None) -> None:
        """Count a visit of ``step``, which the sprint has just been moved to."""

        if step:
            self.step_visit_numbers[step] = int(self.step_visit_numbers.get(step, 0)) + 1


#: How a step made a task: from its own declaration, or from a check's recorded failure.
MADE_FROM_TEMPLATE = "template"
MADE_FROM_FAILURE = "failure"


@dataclass(frozen=True, slots=True)
class TaskOrigin:
    """Which step of which sprint made a task, and from what (ADR-0053 decision 5)."""

    task_id: str
    project_id: str
    instance_id: str
    #: The instance's owner: a sprint.
    owner_kind: str
    owner_id: str
    step: str
    visit: int | None
    made_from: str
    #: For a fix made from a failure: the check that failed.
    failed_step: str | None = None
    created_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "owner_kind": self.owner_kind,
            "sprint_id": self.owner_id if self.owner_kind == "sprint" else None,
            "step": self.step,
            "visit": self.visit,
            "made_from": self.made_from,
            "failed_step": self.failed_step,
            "created_at": self.created_at,
        }
