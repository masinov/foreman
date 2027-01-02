"""The manager put in charge of a project: its mandates, what it decided, what its turns cost."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any
from uuid import uuid4

from ..domain.mandates import Mandate, MandateDecision
from .base import StoreBase

_COLUMNS = (
    "id, project_id, goal, sprint_ids_json, until_at, daily_limit_usd, given_by, given_at, "
    "changed_by, changed_at, ended_at, ended_by, ended_kind, ended_why, told_limit"
)
#: What a saved mandate may change: not whose it is, nor when it was given.
_UPDATES = ", ".join(
    f"{column} = excluded.{column}"
    for column in _COLUMNS.split(", ")
    if column not in ("id", "project_id", "given_by", "given_at")
)
_DECISION_COLUMNS = (
    "id, mandate_id, project_id, proposal_id, position, kind, task_ids, sprint_id, step, subject, "
    "what, why, on_behalf_of, at"
)


def _row_to_mandate(row: Any) -> Mandate:
    return Mandate(
        id=row["id"],
        project_id=row["project_id"],
        goal=row["goal"],
        sprint_ids=tuple(json.loads(row["sprint_ids_json"])),
        until_at=row["until_at"],
        daily_limit_usd=float(row["daily_limit_usd"]),
        given_by=row["given_by"],
        given_at=row["given_at"],
        changed_by=row["changed_by"],
        changed_at=row["changed_at"],
        ended_at=row["ended_at"],
        ended_by=row["ended_by"],
        ended_kind=row["ended_kind"],
        ended_why=row["ended_why"],
        told_limit=row["told_limit"],
    )


def _row_to_decision(row: Any) -> MandateDecision:
    return MandateDecision(
        id=row["id"],
        mandate_id=row["mandate_id"],
        project_id=row["project_id"],
        proposal_id=row["proposal_id"],
        position=int(row["position"]),
        kind=row["kind"],
        task_ids=tuple(row["task_ids"] or ()),
        sprint_id=row["sprint_id"],
        step=row["step"],
        subject=row["subject"],
        what=row["what"],
        why=row["why"],
        on_behalf_of=row["on_behalf_of"],
        at=row["at"],
    )


class MandateStore(StoreBase):
    """Mandates, the manager's own decisions under them, and the cost of its turns."""

    def save_mandate(self, mandate: Mandate) -> Mandate:
        """Insert a mandate, or write what may change of one."""

        values = (
            mandate.id,
            mandate.project_id,
            mandate.goal,
            json.dumps(list(mandate.sprint_ids)),
            mandate.until_at,
            mandate.daily_limit_usd,
            mandate.given_by,
            mandate.given_at,
            mandate.changed_by,
            mandate.changed_at,
            mandate.ended_at,
            mandate.ended_by,
            mandate.ended_kind,
            mandate.ended_why,
            mandate.told_limit,
        )
        self._write(
            lambda connection: connection.execute(
                f"INSERT INTO mandates ({_COLUMNS}) VALUES ({', '.join('%s' for _ in values)}) "
                f"ON CONFLICT (id) DO UPDATE SET {_UPDATES}",
                values,
            )
        )
        return mandate

    def get_mandate(self, mandate_id: str) -> Mandate | None:
        row = self._connection.execute(
            f"SELECT {_COLUMNS} FROM mandates WHERE id = %s", (mandate_id,)
        ).fetchone()
        return _row_to_mandate(row) if row is not None else None

    def running_mandate(self, project_id: str, *, hold: bool = False) -> Mandate | None:
        """The project's mandate that no one has ended, or None.

        With ``hold`` its row is locked to the end of the transaction, so that
        what is decided under it and its end come one after the other.
        """

        row = self._connection.execute(
            f"SELECT {_COLUMNS} FROM mandates WHERE project_id = %s AND ended_at IS NULL"
            + (" FOR UPDATE" if hold else ""),
            (project_id,),
        ).fetchone()
        return _row_to_mandate(row) if row is not None else None

    def running_mandates_given_by(self, giver: str) -> list[Mandate]:
        """Every running mandate a person gave, in any project."""

        rows = self._connection.execute(
            f"SELECT {_COLUMNS} FROM mandates WHERE given_by = %s AND ended_at IS NULL ORDER BY given_at, id",
            (giver,),
        ).fetchall()
        return [_row_to_mandate(row) for row in rows]

    def list_mandates(self, project_id: str, *, limit: int | None = None) -> list[Mandate]:
        """A project's mandates, newest first."""

        rows = self._connection.execute(
            f"SELECT {_COLUMNS} FROM mandates WHERE project_id = %s ORDER BY given_at DESC, id DESC LIMIT %s",
            (project_id, limit),
        ).fetchall()
        return [_row_to_mandate(row) for row in rows]

    def covered_work(self, sprint_ids: Iterable[str]) -> list[tuple[str, tuple[str, ...]]]:
        """The status of each of those sprints that there is, and its tasks' statuses."""

        rows = self._connection.execute(
            "SELECT s.status, COALESCE(array_agg(t.status) FILTER (WHERE t.id IS NOT NULL), '{}') AS tasks "
            "FROM sprints s LEFT JOIN tasks t ON t.sprint_id = s.id WHERE s.id = ANY(%s) GROUP BY s.id, s.status",
            (list(sprint_ids),),
        ).fetchall()
        return [(row["status"], tuple(row["tasks"])) for row in rows]

    def claim_limit_notice(self, mandate_id: str, mark: str) -> bool:
        """Whether ``mark`` (a day and a limit) is still to be told; it is told once."""

        row = self._write(
            lambda connection: connection.execute(
                "UPDATE mandates SET told_limit = %s WHERE id = %s AND ended_at IS NULL "
                "AND told_limit IS DISTINCT FROM %s RETURNING id",
                (mark, mandate_id, mark),
            ).fetchone()
        )
        return row is not None

    # ── what the manager decided ─────────────────────────────────────────

    def add_mandate_decisions(self, decisions: Sequence[MandateDecision]) -> None:
        def _write(connection: Any) -> None:
            for item in decisions:
                connection.execute(
                    f"INSERT INTO mandate_decisions ({_DECISION_COLUMNS}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        item.id, item.mandate_id, item.project_id, item.proposal_id, item.position,
                        item.kind, list(item.task_ids), item.sprint_id, item.step, item.subject,
                        item.what, item.why, item.on_behalf_of, item.at,
                    ),
                )

        self._write(_write)

    def list_mandate_decisions(self, mandate_id: str, *, limit: int | None = None) -> list[MandateDecision]:
        """What was decided under a mandate, newest first."""

        rows = self._connection.execute(
            f"SELECT {_DECISION_COLUMNS} FROM mandate_decisions WHERE mandate_id = %s ORDER BY seq DESC LIMIT %s",
            (mandate_id, limit),
        ).fetchall()
        return [_row_to_decision(row) for row in rows]

    def count_mandate_decisions(self, mandate_id: str) -> int:
        row = self._connection.execute(
            "SELECT COUNT(*) FROM mandate_decisions WHERE mandate_id = %s", (mandate_id,)
        ).fetchone()
        return int(row[0])

    def list_task_mandate_decisions(
        self, task_id: str, *, kinds: Sequence[str] | None = None, step: str | None = None
    ) -> list[MandateDecision]:
        """What the manager decided about a task, under any mandate, oldest first."""

        where, params = "task_ids @> ARRAY[%s]::text[]", [task_id]
        if kinds is not None:
            where += " AND kind = ANY(%s) AND step IS NOT DISTINCT FROM %s"
            params += [list(kinds), step]  # type: ignore[list-item]
        rows = self._connection.execute(
            f"SELECT {_DECISION_COLUMNS} FROM mandate_decisions WHERE {where} ORDER BY seq", tuple(params)
        ).fetchall()
        return [_row_to_decision(row) for row in rows]

    # ── what its turns cost ──────────────────────────────────────────────

    def record_manager_session(self, project_id: str, session_id: str, *, at: str) -> None:
        """A conversation of the manager begins: what it costs is counted from nothing."""

        self._write(
            lambda connection: connection.execute(
                "INSERT INTO manager_turn_costs (id, project_id, session_id, cost_usd, session_total_usd, at) "
                "VALUES (%s, %s, %s, 0, 0, %s)",
                (uuid4().hex, project_id, session_id, at),
            )
        )

    def record_manager_cost(
        self,
        project_id: str,
        *,
        turn_id: str | None,
        session_id: str | None,
        resumed: str | None,
        total_usd: float,
        at: str,
    ) -> float:
        """Record what a turn of the manager cost, from the program's own total, and return it.

        The program counts a conversation it resumes (``resumed``) from its
        start, so a turn costs what the total grew by since the last one
        recorded, a turn that was stopped and told no total among it. A total
        below that is a count that began again, and is the turn's own. Of a
        conversation that began before costs were recorded the first total says
        nothing about one turn: it is kept to count from, and costs nothing.
        """

        def _write(connection: Any) -> float:
            cost = total_usd
            if resumed:
                earlier = connection.execute(
                    "SELECT session_total_usd FROM manager_turn_costs WHERE session_id = %s "
                    "AND project_id = %s AND session_total_usd IS NOT NULL ORDER BY at DESC, id DESC LIMIT 1",
                    (resumed, project_id),
                ).fetchone()
                before = float(earlier[0]) if earlier is not None else total_usd
                cost = total_usd - before if total_usd >= before else total_usd
            connection.execute(
                "INSERT INTO manager_turn_costs (id, project_id, turn_id, session_id, cost_usd, "
                "session_total_usd, at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid4().hex, project_id, turn_id, session_id or resumed, cost, total_usd, at),
            )
            return cost

        return self._write_immediate(_write)

    def manager_spend_since(self, since: str, *, projects: Sequence[str] | None = None) -> float:
        """What the manager's turns since a moment cost, in dollars, in every project or in some."""

        where, params = "at >= %s::timestamptz", [since]
        if projects is not None:
            where += " AND project_id = ANY(%s)"
            params.append(list(projects))  # type: ignore[arg-type]
        row = self._connection.execute(
            f"SELECT COALESCE(SUM(cost_usd), 0) AS cost FROM manager_turn_costs WHERE {where}", tuple(params)
        ).fetchone()
        return float(row["cost"])
