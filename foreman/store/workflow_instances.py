"""Workflow instances (``domain/workflow_instances.py``): written once, never deleted."""

from __future__ import annotations

from typing import Any

from ..domain.workflow_instances import WorkflowInstance
from .base import StoreBase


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

    def start_workflow_instance(self, instance: WorkflowInstance) -> WorkflowInstance:
        """Record ``instance`` unless its owner has one; return the one that stands.

        An owner has one instance. Two engines starting the same owner at
        once (a takeover) write one: the second gets the first's.
        """

        def _start(connection: Any) -> None:
            if instance.owner_kind == "task":
                self.check_task_fence(connection, instance.owner_id)
            connection.execute(
                """
                INSERT INTO workflow_instances (
                    id, owner_kind, owner_id, project_id, workflow_id,
                    definition_text, definition_digest, chosen_by, started_at, ended_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                ),
            )

        self._write_immediate(_start)
        stored = self.workflow_instance(instance.owner_kind, instance.owner_id)
        assert stored is not None  # written above, and never deleted
        return stored
