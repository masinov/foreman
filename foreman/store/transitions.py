"""The ledger of moves (``domain/transitions.py``): written with the step, never deleted.

A task's step is written only together with the moves queued on it, in the
same transaction (:meth:`TransitionStore.write_moves`). There is no delete
and no update here, and the table refuses both (migration 68): pruning old
runs and events, deleting a task or a sprint, leave the rows.
"""

from __future__ import annotations

import json
from typing import Any

from ..domain.merge_checks import PassOver
from ..domain.transitions import NO_COMMIT, Transition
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


def _entries(value: Any) -> tuple[dict[str, Any], ...] | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = json.loads(value)
    return tuple(dict(entry) for entry in value)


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
        led_to=_facts(row["led_to_json"]),
        passed_over=_entries(row["passed_over_json"]),
        rested_on=_entries(row["rested_on_json"]),
        at=_text(row["at"]) or "",
    )


#: The insert of one row; the instance is the owner's, read in the same statement.
INSERT_TRANSITION_SQL = """
    INSERT INTO transitions (
        id, project_id, owner_kind, owner_id, instance_id, from_step, to_step,
        outcome, made_by, actor, reason, subject, run_id, visit, facts_json,
        default_step, led_to_json, passed_over_json, rested_on_json, at
    ) VALUES (
        %s, %s, %s, %s,
        (SELECT id FROM workflow_instances WHERE owner_kind = %s AND owner_id = %s),
        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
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
        _json_dumps(dict(move.led_to)) if move.led_to is not None else None,
        _json_dumps([dict(entry) for entry in move.passed_over]) if move.passed_over else None,
        _json_dumps([dict(ref) for ref in move.rested_on]) if move.rested_on is not None else None,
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
            "AND subject IS NOT NULL AND subject <> %s ORDER BY seq DESC LIMIT 1",
            (owner_kind, owner_id, NO_COMMIT),
        ).fetchone()
        return row["subject"] if row is not None else None

    def transitions(self, owner_id: str, *, owner_kind: str = "task") -> list[Transition]:
        """An owner's moves, in the order they were made."""

        rows = self._connection.execute(
            "SELECT * FROM transitions WHERE owner_kind = %s AND owner_id = %s ORDER BY seq",
            (owner_kind, owner_id),
        ).fetchall()
        return [_row_to_transition(row) for row in rows]

    def last_person_move_at(self, task_id: str, outcome: str, event_type: str) -> str | None:
        """When a person last made the move ``outcome`` (``reopen``, ``complete``) of a task, or None.

        From the ledger of moves, which retention never prunes. The move's
        audit event (``event_type``) is asked too, for one made before the
        ledger was kept.
        """

        row = self._connection.execute(
            "SELECT max(made.at) AS at FROM ("
            "SELECT at FROM transitions WHERE owner_kind = 'task' AND owner_id = %s "
            "AND made_by = 'override' AND outcome = %s "
            "UNION ALL SELECT timestamp FROM events WHERE task_id = %s AND event_type = %s) AS made",
            (task_id, outcome, task_id, event_type),
        ).fetchone()
        return row["at"] if row is not None else None

    def write_moves_alone(self, moves: list[Transition]) -> None:
        """Insert ``moves`` that change no step (a merge waiver), in a transaction of their own.

        The task's row is not written: a waiver is given while the engine may
        be writing it, and changes nothing the engine writes.
        """

        def _write(connection: Any) -> None:
            self.write_moves(connection, moves)

        self._write(_write)

    def get_transition(self, transition_id: str) -> Transition | None:
        """One move by its id."""

        row = self._connection.execute(
            "SELECT * FROM transitions WHERE id = %s", (transition_id,)
        ).fetchone()
        return _row_to_transition(row) if row is not None else None

    def pass_overs(self, task_id: str, check: str | None = None) -> list[PassOver]:
        """The checks a person passed over for a task, latest first, without the revoked.

        Read from the task's override moves (``passed_over_json``); ``check``
        keeps those of one check. Whether one still holds for the task's
        branch now is the guard's to judge (``domain/merge_checks.py``).
        """

        rows = self._connection.execute(
            """
            SELECT t.id, t.actor, t.passed_over_json FROM transitions AS t
            WHERE t.owner_kind = 'task' AND t.owner_id = %s AND t.made_by = 'override'
              AND t.passed_over_json IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM override_revocations AS r WHERE r.transition_id = t.id
              )
            ORDER BY t.seq DESC
            """,
            (task_id,),
        ).fetchall()
        found: list[PassOver] = []
        for row in rows:
            for entry in _entries(row["passed_over_json"]) or ():
                passed = PassOver.from_mapping(entry, transition_id=row["id"], actor=row["actor"])
                if check is None or passed.check == check:
                    found.append(passed)
        return found

    def revoked_overrides(self, owner_id: str, *, owner_kind: str = "task") -> set[str]:
        """The ids of an owner's overrides whose pass-overs a person revoked."""

        rows = self._connection.execute(
            "SELECT transition_id FROM override_revocations WHERE owner_kind = %s AND owner_id = %s",
            (owner_kind, owner_id),
        ).fetchall()
        return {row["transition_id"] for row in rows}

    def is_revoked(self, transition_id: str) -> bool:
        """Whether a person revoked what an override passed over."""

        row = self._connection.execute(
            "SELECT 1 FROM override_revocations WHERE transition_id = %s", (transition_id,)
        ).fetchone()
        return row is not None

    def revoke_override(
        self, transition: Transition, *, revoked_by: str, revoked_at: str
    ) -> bool:
        """Record that what an override passed over no longer holds. False when it was revoked already.

        The move stays as it was (the ledger is not changed); the revocation
        is a row of its own.
        """

        def _write(connection: Any) -> int:
            cursor = connection.execute(
                """
                INSERT INTO override_revocations (
                    transition_id, project_id, owner_kind, owner_id, revoked_by, revoked_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (transition_id) DO NOTHING
                """,
                (
                    transition.id,
                    transition.project_id,
                    transition.owner_kind,
                    transition.owner_id,
                    revoked_by,
                    revoked_at,
                ),
            )
            return cursor.rowcount

        return self._write(_write) > 0
