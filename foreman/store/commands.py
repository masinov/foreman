"""Commands queued for a project's resident engine."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from ..domain.models import (
    ENGINE_COMMAND_STATUSES,
    ENGINE_COMMANDS,
    BackendWait,
    EngineCommand,
    utc_now_text,
)

from .base import (
    StoreBase,
)
from .rows import (
    _row_to_backend_wait,
    _row_to_engine_command,
)


class EngineCommandStore(StoreBase):
    """Commands queued for a project's resident engine."""

    def enqueue_engine_command(
        self,
        *,
        project_id: str,
        command: str,
        requested_by: str,
        task_id: str | None = None,
        command_id: str | None = None,
        backend: str | None = None,
    ) -> EngineCommand:
        """Queue one control instruction for the project's resident engine.

        The insert's commit rings the doorbell (``NOTIFY``) — so a resident engine
        sitting in its idle wait notices the command without polling any table.
        """

        if command not in ENGINE_COMMANDS:
            raise ValueError(
                f"Unknown engine command {command!r}. "
                f"Expected one of: {', '.join(ENGINE_COMMANDS)}."
            )
        record = EngineCommand(
            id=command_id or f"cmd-{uuid4().hex[:12]}",
            project_id=project_id,
            command=command,  # type: ignore[arg-type]
            requested_by=requested_by,
            task_id=task_id,
            backend=backend,
        )

        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO engine_commands (
                    id, project_id, command, task_id, requested_by, requested_at,
                    status, acknowledged_at, completed_at, result_detail, backend
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    record.id,
                    record.project_id,
                    record.command,
                    record.task_id,
                    record.requested_by,
                    record.requested_at,
                    record.status,
                    record.acknowledged_at,
                    record.completed_at,
                    record.result_detail,
                    record.backend,
                ),
            )

        self._write(_write)
        return record

    def get_engine_command(self, command_id: str) -> EngineCommand | None:
        """Return one engine command by identifier."""

        row = self._connection.execute(
            "SELECT * FROM engine_commands WHERE id = %s",
            (command_id,),
        ).fetchone()
        return _row_to_engine_command(row) if row else None

    def list_engine_commands(
        self,
        project_id: str,
        *,
        status: str | None = None,
        limit: int = 20,
    ) -> list[EngineCommand]:
        """List a project's engine commands, most recently requested first."""

        conditions = ["project_id = %s"]
        params: list[Any] = [project_id]
        if status is not None:
            conditions.append("status = %s")
            params.append(status)
        params.append(max(0, int(limit)))
        rows = self._connection.execute(
            f"""
            SELECT * FROM engine_commands
            WHERE {' AND '.join(conditions)}
            ORDER BY requested_at DESC, id DESC
            LIMIT %s
            """,
            tuple(params),
        ).fetchall()
        return [_row_to_engine_command(row) for row in rows]

    def run_requested_task_ids(self, project_id: str) -> set[str]:
        """Ids of the tasks a ``run_task`` command is still waiting to start.

        A command is waiting while it is ``pending`` or ``acknowledged``; the
        engine completes it when it starts the task, and a rejected one never
        was a request that would be honoured.
        """

        rows = self._connection.execute(
            """
            SELECT DISTINCT task_id FROM engine_commands
            WHERE project_id = %s AND command = 'run_task' AND task_id IS NOT NULL
              AND status IN ('pending', 'acknowledged')
            """,
            (project_id,),
        ).fetchall()
        return {str(row["task_id"]) for row in rows}

    def next_pending_engine_command(self, project_id: str) -> EngineCommand | None:
        """Return the oldest pending command for a project, or None.

        Ordering is by request time so commands are applied in the order they
        were asked for; ``id`` breaks a tie between two commands queued in
        the same microsecond.
        """

        row = self._connection.execute(
            """
            SELECT * FROM engine_commands
            WHERE project_id = %s AND status = 'pending'
            ORDER BY requested_at ASC, id ASC
            LIMIT 1
            """,
            (project_id,),
        ).fetchone()
        return _row_to_engine_command(row) if row else None

    def mark_engine_command(
        self,
        command_id: str,
        status: str,
        *,
        detail: str | None = None,
    ) -> EngineCommand | None:
        """Advance one command's lifecycle and record why.

        ``acknowledged`` stamps ``acknowledged_at``; ``completed`` and
        ``rejected`` stamp ``completed_at``. Returns the updated row, or None
        when the command no longer exists.
        """

        if status not in ENGINE_COMMAND_STATUSES:
            raise ValueError(
                f"Unknown engine command status {status!r}. "
                f"Expected one of: {', '.join(ENGINE_COMMAND_STATUSES)}."
            )
        now = utc_now_text()

        def _write(connection: Any) -> None:
            assignments = ["status = %s"]
            params: list[Any] = [status]
            if status == "acknowledged":
                assignments.append("acknowledged_at = %s")
                params.append(now)
            elif status in {"completed", "rejected"}:
                assignments.append("completed_at = %s")
                params.append(now)
            if detail is not None:
                assignments.append("result_detail = %s")
                params.append(detail)
            params.append(command_id)
            connection.execute(
                f"UPDATE engine_commands SET {', '.join(assignments)} WHERE id = %s",
                tuple(params),
            )

        self._write(_write)
        return self.get_engine_command(command_id)


class BackendWaitStore(StoreBase):
    """The resident engine's waits for spent usage windows, one per backend (ADR-0051)."""

    def set_backend_wait(
        self,
        *,
        project_id: str,
        backend: str,
        holder_id: str,
        until_at: str,
        retry_after: str | None,
        detail: str,
    ) -> BackendWait:
        """Record that ``holder_id`` holds ``backend``'s steps until ``until_at``.

        A wait for the same backend replaces the one before it.
        """

        record = BackendWait(
            project_id=project_id,
            backend=backend,
            holder_id=holder_id,
            until_at=until_at,
            retry_after=retry_after,
            detail=detail,
            recorded_at=utc_now_text(),
        )

        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO backend_waits (
                    project_id, backend, holder_id, until_at, retry_after, detail, recorded_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (project_id, backend) DO UPDATE SET
                    holder_id = EXCLUDED.holder_id,
                    until_at = EXCLUDED.until_at,
                    retry_after = EXCLUDED.retry_after,
                    detail = EXCLUDED.detail,
                    recorded_at = EXCLUDED.recorded_at
                """,
                (
                    record.project_id,
                    record.backend,
                    record.holder_id,
                    record.until_at,
                    record.retry_after,
                    record.detail,
                    record.recorded_at,
                ),
            )

        self._write(_write)
        return record

    def clear_backend_waits(self, project_id: str, *, backend: str | None = None) -> int:
        """Remove the project's waits, or one backend's. Returns how many were removed."""

        conditions = ["project_id = %s"]
        params: list[Any] = [project_id]
        if backend is not None:
            conditions.append("backend = %s")
            params.append(backend)

        def _write(connection: Any) -> int:
            cursor = connection.execute(
                f"DELETE FROM backend_waits WHERE {' AND '.join(conditions)}",
                tuple(params),
            )
            return int(cursor.rowcount)

        return self._write(_write)

    def list_backend_waits(
        self, project_id: str, *, holder_id: str | None = None
    ) -> list[BackendWait]:
        """The project's waits by backend, or only those ``holder_id`` keeps."""

        conditions = ["project_id = %s"]
        params: list[Any] = [project_id]
        if holder_id is not None:
            conditions.append("holder_id = %s")
            params.append(holder_id)
        rows = self._connection.execute(
            f"SELECT * FROM backend_waits WHERE {' AND '.join(conditions)} ORDER BY backend",
            tuple(params),
        ).fetchall()
        return [_row_to_backend_wait(row) for row in rows]
