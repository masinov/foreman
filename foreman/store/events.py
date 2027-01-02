"""Events and the queries the activity feeds use."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..domain.errors import ForemanError
from ..domain.mandates import mandate_mark
from ..domain.models import (
    Event,
)

from . import fragments
from .base import (
    StoreBase,
    _PRUNE_PROTECTED_TASK_STATUSES,
    retried_on_lock,
)
from .rows import (
    _json_dumps,
    _row_to_event,
)
from .workflow_instances import ROW_INSTANCE_SQL


class EventStore(StoreBase):
    """Events and the queries the activity feeds use."""

    def get_latest_event_timestamp(self, run_id: str) -> str | None:
        """Return the latest persisted event timestamp for one run, if any."""

        row = self._connection.execute(
            """
            SELECT timestamp FROM events
            WHERE run_id = %s
            ORDER BY timestamp DESC, seq DESC, id DESC
            LIMIT 1
            """,
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        timestamp = row["timestamp"]
        return str(timestamp) if timestamp else None

    def save_event(self, event: Event) -> Event:
        """Insert or update an event record.

        A new event takes the next number of its project from the counter on
        the project's row, in the transaction that writes it. The row's lock is
        held to the commit, so two writers number their events one after the
        other and the numbers commit in order: a reader that has read up to a
        number never finds a lower one committed later (ADR-0047 section 2).
        An event written again keeps its number.

        An event of a task carries its task's instance, read from the task
        when the event names none; an event of a sprint's run names its
        sprint's instance and no task. ``event.instance_id`` is set to the
        one written.

        An event saved while the manager's own decision is applied
        (``domain.mandates.decided_under``) carries the mandate, the person it
        is for and the sentence of why, whichever part writes it.
        """

        event.payload = {**event.payload, **mandate_mark()}

        def _write_event(connection: Any) -> None:
            written.clear()
            self.check_task_fence(connection, event.task_id)
            fields = (
                event.run_id,
                event.task_id,
                event.sprint_id,
                event.finding_id,
                event.project_id,
                event.event_type,
                event.role_id,
                event.timestamp,
                _json_dumps(event.payload),
            )
            exists = connection.execute(
                "SELECT 1 FROM events WHERE id = %s", (event.id,)
            ).fetchone()
            if exists is not None:
                row = connection.execute(
                    f"""
                    UPDATE events SET
                        run_id = %s, task_id = %s, sprint_id = %s, finding_id = %s,
                        project_id = %s, event_type = %s, role_id = %s, timestamp = %s,
                        payload_json = %s,
                        instance_id = COALESCE(instance_id, {ROW_INSTANCE_SQL})
                    WHERE id = %s
                    RETURNING seq, instance_id
                    """,
                    (*fields, event.instance_id, event.task_id, event.id),
                ).fetchone()
                written.append(int(row["seq"]))
                event.instance_id = row["instance_id"]
                return
            number = self._next_event_number(connection, event.project_id)
            row = connection.execute(
                f"""
                INSERT INTO events (
                    run_id, task_id, sprint_id, finding_id, project_id, event_type,
                    role_id, timestamp, payload_json, id, seq, instance_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, {ROW_INSTANCE_SQL})
                RETURNING instance_id
                """,
                (*fields, event.id, number, event.instance_id, event.task_id),
            ).fetchone()
            written.append(number)
            event.instance_id = row["instance_id"]

        written: list[int] = []
        self._write_immediate(_write_event)
        event.seq = written[-1]
        return event

    @staticmethod
    def _next_event_number(connection: Any, project_id: str) -> int:
        """The project's next event number, taken under the lock of its row."""

        bumped = connection.execute(
            "UPDATE projects SET event_seq = event_seq + 1 WHERE id = %s RETURNING event_seq",
            (project_id,),
        ).fetchone()
        if bumped is None:
            raise ForemanError(
                f"An event cannot be written for project {project_id!r}: there is no such project."
            )
        return int(bumped[0])

    def list_events_after_number(
        self, project_id: str, after: int, *, limit: int | None = None
    ) -> list[Event]:
        """A project's events numbered above ``after``, in number order.

        What a reader that remembers the last number it saw calls: the numbers
        commit in order, so it skips nothing (``save_event``).
        """

        sql = "SELECT * FROM events WHERE project_id = %s AND seq > %s ORDER BY seq ASC"
        params: list[Any] = [project_id, int(after)]
        if limit is not None:
            sql += " LIMIT %s"
            params.append(limit)
        rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [_row_to_event(row) for row in rows]

    def latest_event_number(self, project_id: str) -> int:
        """The number of a project's newest committed event; 0 when it has none."""

        row = self._connection.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE project_id = %s", (project_id,)
        ).fetchone()
        return int(row[0])

    def get_event(self, event_id: str) -> Event | None:
        """Return one event by identifier."""

        row = self._connection.execute(
            "SELECT * FROM events WHERE id = %s",
            (event_id,),
        ).fetchone()
        return _row_to_event(row) if row else None

    def _get_event_cursor_marker(self, event_id: str) -> Any | None:
        """Return the project, number and timestamp an incremental event query goes on from."""

        return self._connection.execute(
            "SELECT project_id, seq, timestamp FROM events WHERE id = %s",
            (event_id,),
        ).fetchone()

    def has_event(
        self, *, task_id: str, event_type: str, run_id: str | None = None
    ) -> bool:
        """Return whether one task (or one run of it) has already recorded an event of this type.

        Used for events that must be written once per task (the resolved
        policy matrix), which would otherwise be re-emitted every time a task
        resumes, and once per run (a block's attention turn).
        """

        sql = "SELECT 1 FROM events WHERE task_id = %s AND event_type = %s"
        params: tuple[Any, ...] = (task_id, event_type)
        if run_id is not None:
            sql += " AND run_id = %s"
            params += (run_id,)
        row = self._connection.execute(sql + " LIMIT 1", params).fetchone()
        return row is not None

    def last_project_event(self, project_id: str, event_types: Sequence[str]) -> Event | None:
        """The project's newest event of any of these types, or None."""

        row = self._connection.execute(
            "SELECT * FROM events WHERE project_id = %s AND event_type = ANY(%s) "
            "ORDER BY seq DESC LIMIT 1",
            (project_id, list(event_types)),
        ).fetchone()
        return _row_to_event(row) if row is not None else None

    def last_worktree_event(self, project_id: str, event_type: str, path: str) -> Event | None:
        """The project's newest event of one type about the worktree at ``path``, or None."""

        row = self._connection.execute(
            "SELECT e.* FROM events e WHERE e.project_id = %s AND e.event_type = %s "
            f"AND {fragments.json_text('e.payload_json', 'path')} = %s ORDER BY e.seq DESC LIMIT 1",
            (project_id, event_type, path),
        ).fetchone()
        return _row_to_event(row) if row is not None else None

    def latest_task_event(self, task_id: str, event_type: str) -> Event | None:
        """The task's most recent event of one type, or None."""

        row = self._connection.execute(
            "SELECT e.* FROM events e WHERE e.task_id = %s AND e.event_type = %s "
            "ORDER BY e.timestamp DESC, e.seq DESC, e.id DESC LIMIT 1",
            (task_id, event_type),
        ).fetchone()
        return _row_to_event(row) if row is not None else None

    def event_task_ids(self, project_id: str, event_type: str, *, sprint_id: str) -> list[str]:
        """The tasks a project's events of one type name for a sprint, oldest first, each once.

        The sprint is the one the event's payload names (``sprint_id``), which
        is not where the task is now. Only the matching events are read: a
        project's whole history is never loaded for this (FOR-356).
        """

        rows = self._connection.execute(
            "SELECT e.task_id FROM events e WHERE e.project_id = %s AND e.event_type = %s "
            f"AND {fragments.json_text('e.payload_json', 'sprint_id')} = %s "
            "AND e.task_id <> '' ORDER BY e.timestamp ASC, e.seq ASC, e.id ASC",
            (project_id, event_type, sprint_id),
        ).fetchall()
        return list(dict.fromkeys(row["task_id"] for row in rows))

    def last_recorded_merge(self, task_id: str) -> Event | None:
        """The task's ``engine.merge`` event that was recorded last, or None.

        Not the one with the latest time: a merge a person made by hand is
        stamped with its commit's time, and may be recorded after a merge
        whose commit is newer (``domain.hand_merge.merge_recorded_at``).
        """

        row = self._connection.execute(
            "SELECT e.* FROM events e WHERE e.task_id = %s AND e.event_type = 'engine.merge' "
            "ORDER BY COALESCE((e.payload_json->>'recorded_at')::timestamptz, e.timestamp) DESC, "
            "e.seq DESC, e.id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        return _row_to_event(row) if row is not None else None

    def list_events(
        self,
        *,
        run_id: str | None = None,
        task_id: str | None = None,
        project_id: str | None = None,
        after_event_id: str | None = None,
        limit: int | None = None,
        instance_id: str | None = None,
    ) -> list[Event]:
        """List events filtered by run, task, workflow instance and or project.

        By instance, a sprint's events are read (they have no task), and a
        task's from when its instance started.
        """

        filters: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            filters.append("e.run_id = %s")
            params.append(run_id)
        if instance_id is not None:
            filters.append("e.instance_id = %s")
            params.append(instance_id)
        if task_id is not None:
            filters.append("e.task_id = %s")
            params.append(task_id)
        if project_id is not None:
            filters.append("e.project_id = %s")
            params.append(project_id)
        if after_event_id is not None:
            marker = self._get_event_cursor_marker(after_event_id)
            if marker is None:
                return []
            # Read by number, in the event's own project: what committed
            # after the marker has a higher number (``save_event``).
            filters.append("e.project_id = %s AND e.seq > %s")
            params.extend([marker["project_id"], marker["seq"]])

        sql = "SELECT e.* FROM events e"
        if filters:
            sql = f"{sql} WHERE {' AND '.join(filters)}"
        if after_event_id is not None:
            sql = f"{sql} ORDER BY e.seq ASC"
        else:
            sql = f"{sql} ORDER BY e.timestamp ASC, e.seq ASC, e.id ASC"
        if limit is not None:
            sql = f"{sql} LIMIT %s"
            params.append(limit)

        rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [_row_to_event(row) for row in rows]

    def list_sprint_events(
        self,
        sprint_id: str,
        *,
        after_event_id: str | None = None,
        before_event_id: str | None = None,
        limit: int | None = None,
        event_types: Sequence[str] | None = None,
    ) -> list[Event]:
        """List a sprint's events in display order: its tasks' and its own (ADR-0037).

        Its own are those it is the owner of (``sprint_id``) and those of the
        runs of the workflow instance it owns, which have no task (FOR-278).

        ``event_types`` keeps only events of those types.

        Pass ``after_event_id`` to fetch events newer than a known cursor
        (used by the SSE stream to deliver incremental updates).
        Pass ``before_event_id`` to fetch events older than a known cursor
        (used by the activity panel load-more control).
        """

        sql, params = self._sprint_events_sql(sprint_id, event_types)
        order = "ASC"
        marker = None
        if after_event_id is not None or before_event_id is not None:
            marker = self._get_event_cursor_marker(after_event_id or before_event_id or "")
            if marker is None:
                return []
        # By number, in the event's own project, both ways (``save_event``): a
        # sprint's events are one project's, the first page is the highest numbers
        # (``list_recent_sprint_events``), so what lies before a cursor is what
        # has a lower number, whatever the clocks said.
        if after_event_id is not None:
            sql += " WHERE project_id = %s AND seq > %s ORDER BY seq ASC"
            params.extend([marker["project_id"], marker["seq"]])
        elif before_event_id is not None:
            order = "DESC"
            sql += " WHERE project_id = %s AND seq < %s ORDER BY seq DESC"
            params.extend([marker["project_id"], marker["seq"]])
        else:
            sql += " ORDER BY seq ASC, id ASC"
        if limit is not None:
            sql += " LIMIT %s"
            params.append(limit)
        events = [_row_to_event(row) for row in self._connection.execute(sql, tuple(params)).fetchall()]
        if order == "DESC":
            events.reverse()
        return events

    def list_recent_sprint_events(
        self, sprint_id: str, *, limit: int = 50, event_types: Sequence[str] | None = None
    ) -> list[Event]:
        """Return the most recent sprint events, oldest first: the highest numbers.

        The sprint's events are one project's, so their numbers order them as
        they committed, and the newest is where ``after_event_id`` goes on from
        (``list_recent_events``).
        """

        if limit <= 0:
            return []
        sql, params = self._sprint_events_sql(sprint_id, event_types)
        sql += " ORDER BY seq DESC, id DESC LIMIT %s"
        params.append(limit)
        events = [_row_to_event(row) for row in self._connection.execute(sql, tuple(params)).fetchall()]
        events.reverse()
        return events

    @staticmethod
    def _sprint_events_sql(
        sprint_id: str, event_types: Sequence[str] | None
    ) -> tuple[str, list[Any]]:
        """The events of a sprint's tasks and the sprint's own, as one set to filter and order."""

        type_clause = ""
        type_params: list[Any] = []
        if event_types:
            type_clause = f" AND e.event_type IN ({', '.join('%s' for _ in event_types)})"
            type_params = list(event_types)
        sql = f"""
            SELECT * FROM (
                SELECT e.*
                FROM events e INNER JOIN tasks t ON t.id = e.task_id
                WHERE t.sprint_id = %s{type_clause}
                UNION ALL
                SELECT e.*
                FROM events e
                WHERE e.sprint_id = %s{type_clause}
                UNION ALL
                SELECT e.*
                FROM events e INNER JOIN workflow_instances i ON i.id = e.instance_id
                WHERE e.task_id IS NULL AND e.sprint_id IS NULL
                  AND i.owner_kind = 'sprint' AND i.owner_id = %s{type_clause}
            ) AS sprint_events
        """
        return sql, [
            sprint_id, *type_params, sprint_id, *type_params, sprint_id, *type_params,
        ]

    def list_recent_events(
        self,
        *,
        run_id: str | None = None,
        task_id: str | None = None,
        project_id: str | None = None,
        limit: int = 10,
        instance_id: str | None = None,
    ) -> list[Event]:
        """Return the most recent events, oldest first.

        "Most recent" is the highest numbers (``save_event``) within the run,
        task or project asked for: the newest of the page is the one a reader
        goes on from (``after_event_id``), and it is the newest committed, so
        an event that committed later with an earlier time is not sent twice.
        With none of the three, events of every project have no one order of
        numbers and the time orders them.
        """

        if limit <= 0:
            return []

        filters: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            filters.append("run_id = %s")
            params.append(run_id)
        if task_id is not None:
            filters.append("task_id = %s")
            params.append(task_id)
        if instance_id is not None:
            filters.append("instance_id = %s")
            params.append(instance_id)
        if project_id is not None:
            filters.append("project_id = %s")
            params.append(project_id)

        sql = "SELECT * FROM events"
        if filters:
            sql = f"{sql} WHERE {' AND '.join(filters)}"
        if filters:
            sql = f"{sql} ORDER BY seq DESC, id DESC LIMIT %s"
        else:
            sql = f"{sql} ORDER BY timestamp DESC, seq DESC, id DESC LIMIT %s"
        params.append(limit)

        rows = self._connection.execute(sql, tuple(params)).fetchall()
        events = [_row_to_event(row) for row in rows]
        events.reverse()
        return events

    @retried_on_lock
    def prune_old_events(
        self,
        *,
        project_id: str,
        older_than: str,
    ) -> int:
        """Delete project events older than one cutoff while preserving active-work history.

        A sprint's own records are never pruned: the sprint page reads its
        tag from them (ADR-0037). Nor are a finding's: it has no run or task,
        and it is the finding's only history (ADR-0045). Nor is what became of
        a mandate of the manager's, whose changes are kept nowhere else. The events of a
        sprint's workflow instance that has not ended are kept, as a task's
        that goes on are (FOR-278). Every merge of a task,
        which a finding's state rests on, is kept for good in ``task_merges``,
        which this never touches.
        """

        with self._connection:
            cursor = self._connection.execute(
                f"""
                DELETE FROM events
                WHERE project_id = %s
                  AND timestamp < %s
                  AND sprint_id IS NULL
                  AND finding_id IS NULL
                  AND event_type NOT LIKE 'mandate.%%'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM tasks
                      WHERE tasks.id = events.task_id
                        AND tasks.status IN ({", ".join("%s" for _ in _PRUNE_PROTECTED_TASK_STATUSES)})
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM workflow_instances i
                      WHERE events.task_id IS NULL AND i.id = events.instance_id
                        AND i.ended_at IS NULL
                  )
                """,
                (
                    project_id,
                    older_than,
                    *_PRUNE_PROTECTED_TASK_STATUSES,
                ),
            )
        return int(cursor.rowcount)
