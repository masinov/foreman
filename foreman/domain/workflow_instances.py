"""A workflow instance: one owner going through one definition (ADR-0053 decision 1).

A task keeps the workflow it started with. When its first step starts, the
engine pins the definition of its workflow as it is then: the text and its
digest, which workflow it is and how it was chosen. Every later step of the
task, and every reader of its workflow, reads that definition
(``definitions/task_workflow.py``), whatever the project's becomes. An
instance is kept for good: nothing deletes one, not even the task's own
deletion, so the record of what a task ran through outlives it.

Only a task owns one for now; a sprint's instance (``owner_kind`` ``sprint``)
is a later task of ADR-0053. The task's place in its workflow (its step and
its visits) stays on the task until it moves here ("one mechanism in the
end").
"""

from __future__ import annotations

from dataclasses import dataclass

#: Who may own an instance.
OWNER_KINDS: tuple[str, ...] = ("task", "sprint")

#: How an instance's workflow was chosen: the project's, the only way for now.
#: A task naming its own and a project's rules are the next task of ADR-0053.
CHOSEN_BY_PROJECT = "project"
CHOSEN_BY: tuple[str, ...] = (CHOSEN_BY_PROJECT,)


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

    def as_dict(self) -> dict[str, object]:
        """What a reader is shown of it (the text is long: it is left out)."""

        return {
            "id": self.id,
            "owner_kind": self.owner_kind,
            "owner_id": self.owner_id,
            "workflow_id": self.workflow_id,
            "digest": self.definition_digest,
            "chosen_by": self.chosen_by,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }
