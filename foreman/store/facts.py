"""The ledger of facts (``domain/facts.py``): written with what each records, never deleted.

A fact is written in the transaction that writes the record of what it
records (:meth:`FactStore.write_facts`): a step's facts with the event or the
run the engine recorded it on (:meth:`FactStore.save_event_with_facts`,
:meth:`FactStore.save_run_with_facts`), a block's start and end and a
person's decision with the task (``store/tasks.py``, ``store/holds.py``).
There is no delete and no update here, and the table refuses both
(migration 69): pruning old runs and events, deleting a task or a sprint,
leave the rows.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ..domain.facts import Fact, Subject, check_fact
from ..domain.models import Event, Run
from .base import StoreBase
from .rows import _json_dumps


def _text(value: Any) -> str | None:
    """A timestamp column as text, whichever way the driver gives it."""

    if value is None or isinstance(value, str):
        return value
    return value.isoformat()


def _json(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


def _row_to_fact(row: Any) -> Fact:
    return Fact(
        id=row["id"],
        seq=row["seq"],
        project_id=row["project_id"],
        owner_kind=row["owner_kind"],
        owner_id=row["owner_id"],
        instance_id=row["instance_id"],
        step=row["step"],
        visit=row["visit"],
        run_id=row["run_id"],
        name=row["name"],
        value=_json(row["value_json"]),
        level=row["level"],
        actor=row["actor"],
        subject=Subject.from_mapping(_json(row["subject_json"]) or {}),
        at=_text(row["at"]) or "",
    )


#: The insert of one row; the instance is the owner's, read in the same statement.
INSERT_FACT_SQL = """
    INSERT INTO facts (
        id, project_id, owner_kind, owner_id, instance_id, step, visit, run_id,
        name, value_json, level, actor, subject_json, at
    ) VALUES (
        %s, %s, %s, %s,
        (SELECT id FROM workflow_instances WHERE owner_kind = %s AND owner_id = %s),
        %s, %s, %s, %s, %s, %s, %s, %s, %s
    )
    ON CONFLICT (id) DO NOTHING
"""


class FactStore(StoreBase):
    """The facts of each owner, in the order they were written. Nothing deletes one."""

    @staticmethod
    def write_facts(connection: Any, facts: list[Fact]) -> None:
        """Insert ``facts``, inside the caller's transaction (the one that writes the task).

        Each is checked against the registry again: a fact made by hand
        rather than by ``make_fact`` cannot reach the ledger with a level its
        name does not allow.
        """

        for fact in facts:
            check_fact(fact.name, fact.value, fact.level, fact.actor)
            connection.execute(
                INSERT_FACT_SQL,
                (
                    fact.id,
                    fact.project_id,
                    fact.owner_kind,
                    fact.owner_id,
                    fact.owner_kind,
                    fact.owner_id,
                    fact.step,
                    fact.visit,
                    fact.run_id,
                    fact.name,
                    _json_dumps(fact.value),
                    fact.level,
                    fact.actor,
                    _json_dumps(fact.subject.as_dict()),
                    fact.at,
                ),
            )

    def record_facts(self, facts: list[Fact]) -> None:
        """Write ``facts`` in a transaction of their own (a record with no task write of its own).

        Inside an enclosing ``atomic`` block it joins that transaction, as
        every store write does.
        """

        if facts:
            self._write(lambda connection: self.write_facts(connection, facts))

    def save_event_with_facts(self, event: Event, facts: Sequence[Fact]) -> Event:
        """Save ``event`` and write ``facts`` in one transaction: the facts it is the record of.

        Joins an enclosing ``atomic`` block; otherwise both commit together
        or neither does, so a fact is never without its event, nor an event
        the engine wrote without its fact.
        """

        def _write(connection: Any) -> None:
            self.save_event(event)
            self.write_facts(connection, list(facts))

        self._write_immediate(_write)
        return event

    def save_run_with_facts(self, run: Run, facts: Sequence[Fact]) -> Run:
        """Save ``run`` and write ``facts`` in one transaction: the facts its record holds."""

        def _write(connection: Any) -> None:
            self.save_run(run)
            self.write_facts(connection, list(facts))

        self._write_immediate(_write)
        return run

    def facts(
        self,
        owner_id: str,
        *,
        owner_kind: str = "task",
        run_id: str | None = None,
        names: Sequence[str] | None = None,
    ) -> list[Fact]:
        """An owner's facts, in the order they were written; those of one run, or of some names, when asked."""

        where, values = "owner_kind = %s AND owner_id = %s", [owner_kind, owner_id]
        if run_id is not None:
            where, values = f"{where} AND run_id = %s", [*values, run_id]
        if names is not None:
            where, values = f"{where} AND name = ANY(%s)", [*values, list(names)]
        rows = self._connection.execute(
            f"SELECT * FROM facts WHERE {where} ORDER BY seq", tuple(values)
        ).fetchall()
        return [_row_to_fact(row) for row in rows]

    def latest_facts(self, project_id: str, name: str, *, owner_kind: str, limit: int) -> list[Fact]:
        """A project's latest facts of one name, of its tasks or of its sprints, newest first."""

        rows = self._connection.execute(
            "SELECT * FROM facts WHERE project_id = %s AND name = %s AND owner_kind = %s ORDER BY seq DESC LIMIT %s",
            (project_id, name, owner_kind, limit),
        ).fetchall()
        return [_row_to_fact(row) for row in rows]

    def latest_step_given_digests(self, run_id: str) -> tuple[str | None, str | None]:
        """The prompt and fallback digests of ``run_id``'s latest ``step.given`` fact, or ``(None, None)``."""

        row = self._connection.execute(
            "SELECT value_json FROM facts WHERE name = 'step.given' AND run_id = %s "
            "ORDER BY seq DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        if row is None:
            return None, None
        value = _json(row["value_json"]) or {}
        fallback = value.get("fallback")
        fallback_digest = fallback.get("digest") if isinstance(fallback, dict) else None
        return value.get("digest"), fallback_digest
