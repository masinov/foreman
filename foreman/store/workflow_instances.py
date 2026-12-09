"""Workflow instances (``domain/workflow_instances.py``): written once, never deleted."""

from __future__ import annotations

from typing import Any

import json

from ..domain.errors import ForemanError
from ..domain.workflow_instances import SprintPlace, TaskOrigin, WorkflowInstance
from .base import StoreBase
from .facts import FactStore
from .rows import _json_dumps
from .transitions import TransitionStore


#: A row's instance, in an insert: the one the caller names, else its task's
#: (none before the task's instance started, nor for a row with no task).
#: Its two parameters are the instance named and the task.
ROW_INSTANCE_SQL = (
    "COALESCE(CAST(%s AS TEXT), "
    "(SELECT id FROM workflow_instances WHERE owner_kind = 'task' AND owner_id = %s))"
)


class SprintMovedMeanwhile(ForemanError):
    """A sprint's place another writer moved since it was read: nothing was written."""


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


def _row_to_origin(row: Any) -> TaskOrigin:
    created = row["created_at"]
    return TaskOrigin(
        task_id=row["task_id"],
        project_id=row["project_id"],
        instance_id=row["instance_id"],
        owner_kind=row["owner_kind"],
        owner_id=row["owner_id"],
        step=row["step"],
        visit=row["visit"],
        made_from=row["made_from"],
        failed_step=row["failed_step"],
        created_at=created.isoformat() if hasattr(created, "isoformat") else (str(created) if created else None),
    )


def _visits(value: Any) -> dict[str, int]:
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        value = json.loads(value)
    return {str(step): int(number) for step, number in dict(value).items()}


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

    # ── A sprint's place in its workflow (ADR-0053 decision 1) ───────────

    def sprint_place(self, sprint_id: str) -> SprintPlace | None:
        """Where the sprint's instance is, or None when the sprint has none yet."""

        row = self._connection.execute(
            "SELECT * FROM workflow_instances WHERE owner_kind = 'sprint' AND owner_id = %s",
            (sprint_id,),
        ).fetchone()
        if row is None:
            return None
        instance = _row_to_instance(row)
        step = row["current_step"] if "current_step" in row.keys() else None
        return SprintPlace(
            instance=instance,
            sprint_id=sprint_id,
            project_id=instance.project_id,
            workflow_current_step=step,
            step_visit_numbers=_visits(row["step_visit_numbers"] if "step_visit_numbers" in row.keys() else None),
            read_step=step,
        )

    def write_sprint_place(self, place: SprintPlace) -> None:
        """Write the sprint's step, its visits, and the moves and facts queued on it, in one transaction.

        Only if the step is still the one ``place`` was read at: otherwise
        nothing is written and :class:`SprintMovedMeanwhile` is raised. Inside
        an enclosing ``atomic`` block it joins that transaction (a sprint's
        status written with its move). The queues are emptied once written.
        """

        def _write(connection: Any) -> None:
            cursor = connection.execute(
                """
                UPDATE workflow_instances SET current_step = %s, step_visit_numbers = %s
                WHERE id = %s AND current_step IS NOT DISTINCT FROM %s
                """,
                (
                    place.workflow_current_step,
                    _json_dumps(place.step_visit_numbers),
                    place.instance.id,
                    place.read_step,
                ),
            )
            if cursor.rowcount != 1:
                raise SprintMovedMeanwhile(
                    f"Sprint {place.sprint_id!r} was moved from step {place.read_step!r} by another "
                    "writer meanwhile; nothing was written."
                )
            TransitionStore.write_moves(connection, list(place.pending_moves))
            FactStore.write_facts(connection, list(place.pending_facts))

        self._write_immediate(_write)
        place.pending_moves.clear()
        place.pending_facts.clear()
        place.read_step = place.workflow_current_step

    # ── Tasks a step created (ADR-0053 decision 5) ───────────────────────

    def record_task_origin(self, origin: TaskOrigin) -> None:
        """Write which step of which sprint made a task; inside an ``atomic`` block, in its transaction."""

        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO task_origins (
                    task_id, project_id, instance_id, owner_kind, owner_id, step, visit,
                    made_from, failed_step
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    origin.task_id,
                    origin.project_id,
                    origin.instance_id,
                    origin.owner_kind,
                    origin.owner_id,
                    origin.step,
                    origin.visit,
                    origin.made_from,
                    origin.failed_step,
                ),
            )

        self._write_immediate(_write)

    def task_origin(self, task_id: str) -> TaskOrigin | None:
        """Which step of which sprint made the task, or None when a person, an agent or a system filed it."""

        if "task_origins" not in self._table_names():
            return None
        row = self._connection.execute(
            "SELECT * FROM task_origins WHERE task_id = %s", (task_id,)
        ).fetchone()
        return _row_to_origin(row) if row is not None else None

    def tasks_created_by_step(self, instance_id: str, step: str) -> list[TaskOrigin]:
        """The tasks ``step`` of the instance created, in the order it created them: what its cap counts."""

        rows = self._connection.execute(
            "SELECT * FROM task_origins WHERE instance_id = %s AND step = %s ORDER BY created_at, task_id",
            (instance_id, step),
        ).fetchall()
        return [_row_to_origin(row) for row in rows]

    def workflows_named_by_waiting_sprints(self, project_id: str) -> dict[str, list[str]]:
        """The workflows a project's sprints name that have not been activated, each with those sprints' titles."""

        rows = self._connection.execute(
            """
            SELECT s.named_workflow_id, s.title FROM sprints s
            WHERE s.project_id = %s AND s.named_workflow_id IS NOT NULL AND s.status = 'planned'
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_instances w
                  WHERE w.owner_kind = 'sprint' AND w.owner_id = s.id
              )
            ORDER BY s.order_index, s.title
            """,
            (project_id,),
        ).fetchall()
        named: dict[str, list[str]] = {}
        for row in rows:
            named.setdefault(row["named_workflow_id"], []).append(repr(row["title"]))
        return named
