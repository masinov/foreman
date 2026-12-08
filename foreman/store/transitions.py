"""The ledger of moves (``domain/transitions.py``): written with the step, never deleted.

A task's step is written only together with the moves queued on it, in the
same transaction (:meth:`TransitionStore.write_moves`). There is no delete
and no update here, and the table refuses both (migration 68): pruning old
runs and events, deleting a task or a sprint, leave the rows.
"""

from __future__ import annotations

import json
from typing import Any

from ..domain.transitions import Transition
from .base import StoreBase
from .rows import _json_dumps


def _text(value: Any) -> str | None:
    """A timestamp column as text, whichever way the driver gives it."""

    if value is None or isinstance(value, str):
        return value
    return value.isoformat()


def _facts(value: Any) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return json.loads(value)
    return dict(value)


def _row_to_transition(row: Any) -> Transition:
    return Transition(
        id=row["id"],
        seq=row["seq"],
        project_id=row["project_id"],
        owner_kind=row["owner_kind"],
        owner_id=row["owner_id"],
        instance_id=row["instance_id"],
        from_step=row["from_step"],
        to_step=row["to_step"],
        outcome=row["outcome"],
        made_by=row["made_by"],
        actor=row["actor"],
        reason=row["reason"],
        subject=row["subject"],
        run_id=row["run_id"],
        visit=row["visit"],
        facts=_facts(row["facts_json"]),
        default_step=row["default_step"],
        at=_text(row["at"]) or "",
    )


#: The insert of one row; the instance is the owner's, read in the same statement.
INSERT_TRANSITION_SQL = """
    INSERT INTO transitions (
        id, project_id, owner_kind, owner_id, instance_id, from_step, to_step,
        outcome, made_by, actor, reason, subject, run_id, visit, facts_json,
        default_step, at
    ) VALUES (
        %s, %s, %s, %s,
        (SELECT id FROM workflow_instances WHERE owner_kind = %s AND owner_id = %s),
        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
    )
    ON CONFLICT (id) DO NOTHING
"""


def transition_parameters(move: Transition) -> tuple[Any, ...]:
    """The parameters of :data:`INSERT_TRANSITION_SQL` for one move."""

    return (
        move.id,
        move.project_id,
        move.owner_kind,
        move.owner_id,
        move.owner_kind,
        move.owner_id,
        move.from_step,
        move.to_step,
        move.outcome,
        move.made_by,
        move.actor,
        move.reason,
        move.subject,
        move.run_id,
        move.visit,
        _json_dumps(dict(move.facts)) if move.facts is not None else None,
        move.default_step,
        move.at,
    )


class TransitionStore(StoreBase):
    """The moves of each owner, in the order they were made. Nothing deletes one."""

    @staticmethod
    def write_moves(connection: Any, moves: list[Transition]) -> None:
        """Insert ``moves``, inside the caller's transaction (the one that writes the step)."""

        for move in moves:
            connection.execute(INSERT_TRANSITION_SQL, transition_parameters(move))

    @staticmethod
    def latest_subject(connection: Any, owner_id: str, *, owner_kind: str = "task") -> str | None:
        """The commit an owner's latest move that names one is about, inside the caller's transaction."""

        row = connection.execute(
            "SELECT subject FROM transitions WHERE owner_kind = %s AND owner_id = %s "
            "AND subject IS NOT NULL ORDER BY seq DESC LIMIT 1",
            (owner_kind, owner_id),
        ).fetchone()
        return row["subject"] if row is not None else None

    def transitions(self, owner_id: str, *, owner_kind: str = "task") -> list[Transition]:
        """An owner's moves, in the order they were made."""

        rows = self._connection.execute(
            "SELECT * FROM transitions WHERE owner_kind = %s AND owner_id = %s ORDER BY seq",
            (owner_kind, owner_id),
        ).fetchall()
        return [_row_to_transition(row) for row in rows]
