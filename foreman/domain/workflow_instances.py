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
position and text. A sprint may own one too (``owner_kind`` ``sprint``):
its runs, events and workers' steps belong to the instance and have no task
(FOR-278); the engine starts none yet, a later task of ADR-0053 does. The task's place in its workflow (its step and
its visits) stays on the task until it moves here ("one mechanism in the
end").
"""

from __future__ import annotations

from dataclasses import dataclass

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
