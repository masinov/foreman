"""Workflow instances (``domain/workflow_instances.py``): written once, never deleted."""

from __future__ import annotations

from typing import Any

from ..domain.errors import ForemanError
from ..domain.workflow_instances import WorkflowInstance
from .base import StoreBase


#: A row's instance, in an insert: the one the caller names, else its task's
#: (none before the task's instance started, nor for a row with no task).
#: Its two parameters are the instance named and the task.
ROW_INSTANCE_SQL = (
    "COALESCE(CAST(%s AS TEXT), "
    "(SELECT id FROM workflow_instances WHERE owner_kind = 'task' AND owner_id = %s))"
)


class NamedWorkflowChanged(ForemanError):
    """A task's named workflow changed between the choice of its workflow and its instance's start."""


def _text(value: Any) -> str | None:
    """A timestamp column as text, whichever way the driver gives it."""

    if value is None or isinstance(value, str):
        return value
    return value.isoformat()


def _row_to_instance(row: Any) -> WorkflowInstance:
    return WorkflowInstance(
        id=row["id"],
        owner_kind=row["owner_kind"],
        owner_id=row["owner_id"],
        project_id=row["project_id"],
        workflow_id=row["workflow_id"],
        definition_text=row["definition_text"],
        definition_digest=row["definition_digest"],
        chosen_by=row["chosen_by"],
        started_at=_text(row["started_at"]) or "",
        ended_at=_text(row["ended_at"]),
        rule_position=row["rule_position"] if "rule_position" in row.keys() else None,
        rule_text=row["rule_text"] if "rule_text" in row.keys() else None,
    )


class WorkflowInstanceStore(StoreBase):
    """Each owner's pinned workflow. There is no delete: an instance is kept for good."""

    def workflow_instance(self, owner_kind: str, owner_id: str) -> WorkflowInstance | None:
        """The instance ``owner_kind`` ``owner_id`` owns, or None before it starts."""

        row = self._connection.execute(
            "SELECT * FROM workflow_instances WHERE owner_kind = %s AND owner_id = %s",
            (owner_kind, owner_id),
        ).fetchone()
        return _row_to_instance(row) if row else None

    def get_workflow_instance(self, instance_id: str) -> WorkflowInstance | None:
        """One instance by its id, or None."""

        row = self._connection.execute(
            "SELECT * FROM workflow_instances WHERE id = %s", (instance_id,)
        ).fetchone()
        return _row_to_instance(row) if row else None

    def sprint_workflow_instance(self, sprint_id: str) -> WorkflowInstance | None:
        """The instance ``sprint_id`` owns, or None before it starts."""

        return self.workflow_instance("sprint", sprint_id)

    def workflow_instances(
        self, project_id: str, *, open_only: bool = False
    ) -> list[WorkflowInstance]:
        """A project's instances, oldest first; with ``open_only`` those that have not ended."""

        open_clause = " AND ended_at IS NULL" if open_only else ""
        rows = self._connection.execute(
            f"SELECT * FROM workflow_instances WHERE project_id = %s{open_clause} "
            "ORDER BY started_at, id",
            (project_id,),
        ).fetchall()
        return [_row_to_instance(row) for row in rows]

    def start_workflow_instance(
        self, instance: WorkflowInstance, *, named: str | None = None
    ) -> WorkflowInstance:
        """Record ``instance`` unless its owner has one; return the one that stands.

        An owner has one instance. Two engines starting the same owner at
        once (a takeover) write one: the second gets the first's.

        For a task, ``named`` is the workflow the task named when its
        workflow was chosen: if a person changed it since, nothing is
        written and :class:`NamedWorkflowChanged` is raised, for the caller
        to choose again. Writers hold one lock, so a change of the name
        either comes before this (and is seen) or after (and is refused).

        For a sprint, the sprint must be one of ``instance.project_id``'s
        (the backlog is not a sprint and owns none): its runs, events and
        workers' steps then belong to the instance, with no task (FOR-278).
        """

        def _start(connection: Any) -> None:
            if instance.owner_kind == "task":
                self.check_task_fence(connection, instance.owner_id)
                row = connection.execute(
                    "SELECT named_workflow_id FROM tasks WHERE id = %s", (instance.owner_id,)
                ).fetchone()
                now_named = row["named_workflow_id"] if row is not None else None
                if (now_named or None) != (named or None):
                    raise NamedWorkflowChanged(
                        f"Task {instance.owner_id!r} now names workflow {now_named!r}."
                    )
            elif instance.owner_kind == "sprint":
                sprint = connection.execute(
                    "SELECT project_id, kind FROM sprints WHERE id = %s", (instance.owner_id,)
                ).fetchone()
                if sprint is None or sprint["project_id"] != instance.project_id or sprint["kind"] != "sprint":
                    raise ForemanError(
                        f"Sprint {instance.owner_id!r} is not a sprint of project "
                        f"{instance.project_id!r}: it owns no workflow instance."
                    )
            connection.execute(
                """
                INSERT INTO workflow_instances (
                    id, owner_kind, owner_id, project_id, workflow_id,
                    definition_text, definition_digest, chosen_by, started_at, ended_at,
                    rule_position, rule_text
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (owner_kind, owner_id) DO NOTHING
                """,
                (
                    instance.id,
                    instance.owner_kind,
                    instance.owner_id,
                    instance.project_id,
                    instance.workflow_id,
                    instance.definition_text,
                    instance.definition_digest,
                    instance.chosen_by,
                    instance.started_at,
                    instance.ended_at,
                    instance.rule_position,
                    instance.rule_text,
                ),
            )

        self._write_immediate(_start)
        stored = self.workflow_instance(instance.owner_kind, instance.owner_id)
        assert stored is not None  # written above, and never deleted
        return stored
