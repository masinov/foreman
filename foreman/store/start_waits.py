"""Why a task that could start does not: the selector's record (``domain/start_waits.py``)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..domain.start_waits import StartWait, as_tuple
from .base import StoreBase
from .rows import _json_dumps


def _list(value: Any) -> tuple[str, ...]:
    """A JSON list column, as the driver gives it (text or a list)."""

    if isinstance(value, str):
        value = json.loads(value or "[]")
    return as_tuple(value if isinstance(value, list) else [])


def _row_to_start_wait(row: Any) -> StartWait:
    since = row["since"]
    return StartWait(
        task_id=row["task_id"],
        project_id=row["project_id"],
        reason=row["reason"],
        waits_for=_list(row["waits_for"]),
        paths=_list(row["paths"]),
        since=since if since is None or isinstance(since, str) else since.isoformat(),
    )


class StartWaitStore(StoreBase):
    """The selector's record of why each task passed over waits."""

    def start_waits(self, project_id: str) -> dict[str, StartWait]:
        """The recorded waits of a project's tasks, by task id."""

        rows = self._connection.execute(
            "SELECT * FROM task_start_waits WHERE project_id = %s", (project_id,)
        ).fetchall()
        return {row["task_id"]: _row_to_start_wait(row) for row in rows}

    def clear_start_waits(self, project_id: str, *, reason: str) -> int:
        """Remove the project's recorded waits of one reason. Returns how many were removed."""

        def _clear(connection: Any) -> int:
            cursor = connection.execute(
                "DELETE FROM task_start_waits WHERE project_id = %s AND reason = %s",
                (project_id, reason),
            )
            return int(cursor.rowcount)

        return self._write(_clear)

    def record_start_waits(
        self, project_id: str, waits: Mapping[str, StartWait]
    ) -> bool:
        """Make the project's recorded waits ``waits``; True when anything changed.

        A wait that is the same as the one recorded keeps its ``since``; a
        task no longer passed over loses its record. Nothing is written when
        nothing changed: a write wakes every resident engine, and the
        selector records its choice on every pass.
        """

        recorded = self.start_waits(project_id)
        gone = [task_id for task_id in recorded if task_id not in waits]
        changed = [wait for task_id, wait in waits.items() if not wait.same_as(recorded.get(task_id))]
        if not gone and not changed:
            return False

        def _record(connection: Any) -> bool:
            if gone:
                connection.execute(
                    "DELETE FROM task_start_waits WHERE project_id = %s AND task_id = ANY(%s)",
                    (project_id, gone),
                )
            for wait in changed:
                # A task deleted since it was read has nothing to record.
                connection.execute(
                    """
                    INSERT INTO task_start_waits (task_id, project_id, reason, waits_for, paths, since)
                    SELECT %s, %s, %s, %s, %s, clock_timestamp()
                    WHERE EXISTS (SELECT 1 FROM tasks WHERE id = %s)
                    ON CONFLICT (task_id) DO UPDATE SET
                        reason = excluded.reason,
                        waits_for = excluded.waits_for,
                        paths = excluded.paths,
                        since = excluded.since
                    """,
                    (
                        wait.task_id,
                        project_id,
                        wait.reason,
                        _json_dumps(list(wait.waits_for)),
                        _json_dumps(list(wait.paths)),
                        wait.task_id,
                    ),
                )
            return True

        return self._write(_record)
