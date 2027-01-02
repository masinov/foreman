"""Leases on tasks and the per-project engine lock."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from . import fragments
from ..domain.errors import FencedWriteError
from ..domain.models import (
    EngineLockView,
    Lease,
)
from .base import (
    ENGINE_RESOURCE_TYPE,
    StoreBase,
    retried_on_lock,
)
from .rows import (
    _row_to_lease,
)
from .workers import withdraw_left_worker_steps, worker_running_task


#: Takes a lease: a fencing number one above the resource's highest, and only
#: if no active lease holds the resource. The partial unique index settles two
#: writers that arrive together: the later one finds the row taken and inserts
#: nothing. Parameters: id, project, type, resource, holder, token, seconds,
#: then project, type and resource again.
_INSERT_LEASE_SQL = f"""
    INSERT INTO leases (
        id, project_id, resource_type, resource_id, holder_id,
        lease_token, fencing_token, status,
        acquired_at, heartbeat_at, expires_at, released_at
    )
    SELECT %s, %s, %s, %s, %s, %s, COALESCE(MAX(fencing_token), 0) + 1, 'active',
           clock_timestamp(), clock_timestamp(),
           {fragments.clock_offset("CAST(%s AS DOUBLE PRECISION)")}, NULL
    FROM leases
    WHERE project_id = %s AND resource_type = %s AND resource_id = %s
    ON CONFLICT (project_id, resource_type, resource_id)
        WHERE status = 'active' AND resource_type <> 'resource' DO NOTHING
"""


@dataclass(frozen=True)
class TaskAsRead:
    """What a person's change of a task is made from, compared where it is written (``hold_task_for_change``)."""

    status: str
    step: str | None
    step_start_step: str | None
    step_start_head: str | None
    #: The id of the task's latest transition when it was read, or ``None``.
    last_move: str | None


def _last_move(connection: Any, task_id: str) -> str | None:
    row = connection.execute(
        "SELECT id FROM transitions WHERE owner_kind = 'task' AND owner_id = %s ORDER BY seq DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return str(row["id"]) if row is not None else None


class LeaseStore(StoreBase):
    """Leases on tasks and the per-project engine lock."""

    def get_lease(self, lease_id: str) -> Lease | None:
        """Return one lease by identifier."""
        row = self._connection.execute(
            "SELECT * FROM leases WHERE id = %s",
            (lease_id,),
        ).fetchone()
        return _row_to_lease(row) if row else None

    def get_active_lease(
        self,
        *,
        project_id: str,
        resource_type: str,
        resource_id: str,
    ) -> Lease | None:
        """Return the active lease for one resource, or None."""
        row = self._connection.execute(
            """
            SELECT * FROM leases
            WHERE project_id = %s
              AND resource_type = %s
              AND resource_id = %s
              AND status = 'active'
            LIMIT 1
            """,
            (project_id, resource_type, resource_id),
        ).fetchone()
        return _row_to_lease(row) if row else None

    @retried_on_lock
    def expire_resource_leases(
        self,
        *,
        project_id: str,
        resource_type: str,
        resource_id: str,
        force: bool = False,
    ) -> int:
        """Mark all active leases for one resource as expired. Returns count of expired leases.

        By default, only leases whose ``expires_at`` is already in the past are
        transitioned. Pass ``force=True`` to expire every active lease for the
        resource regardless of ``expires_at``; used by recovery when the
        original holder is known to be gone and a future lease expiry cannot be
        waited for.
        """
        with self._connection:
            if force:
                cursor = self._connection.execute(
                    """
                    UPDATE leases
                    SET status = 'expired'
                    WHERE project_id = %s
                      AND resource_type = %s
                      AND resource_id = %s
                      AND status = 'active'
                    """,
                    (project_id, resource_type, resource_id),
                )
            else:
                cursor = self._expire_lapsed(project_id, resource_type, resource_id)
            return cursor.rowcount

    def _expire_lapsed(self, project_id: str, resource_type: str, resource_id: str) -> Any:
        """Expire the resource's active lease if its expiry has passed on the database's clock."""

        return self._connection.execute(
            """
            UPDATE leases
            SET status = 'expired'
            WHERE project_id = %s
              AND resource_type = %s
              AND resource_id = %s
              AND status = 'active'
              AND expires_at < clock_timestamp()
            """,
            (project_id, resource_type, resource_id),
        )

    @retried_on_lock
    def acquire_lease(
        self,
        *,
        project_id: str,
        resource_type: str,
        resource_id: str,
        holder_id: str,
        lease_token: str,
        duration_seconds: float = 300.0,
    ) -> Lease | None:
        """Atomically acquire a lease on a resource.

        Returns the new Lease if acquisition succeeded.
        Returns None if an active lease already exists (enforced by the DB's
        unique partial index on active leases). A resource of the registry
        (``resource_type = "resource"``) may have several active leases, as
        many as its holders: those are taken with ``take_resources``, which
        counts them (``foreman.store.resources``).
        Expired leases are transitioned to 'expired' before insertion so they
        do not block reacquisition.

        The fencing_token is auto-incremented: new leases get MAX(existing) + 1.

        A copy of the database gives none (``DatabaseCopyError``): an engine
        leases its project and each task, so whatever starts one is refused.
        """
        self.refuse_on_a_copy()
        lease_id = f"lease-{uuid4().hex[:12]}"

        with self._connection:
            # A lease whose expiry has passed, by the database's clock, no
            # longer blocks the resource.
            self._expire_lapsed(project_id, resource_type, resource_id)

            # One statement takes the fencing number and inserts the lease:
            # a number one above the resource's highest, and only if no
            # active lease holds the resource. The partial unique index
            # settles two writers that arrive together: the later one finds
            # the row taken and inserts nothing.
            cursor = self._connection.execute(
                _INSERT_LEASE_SQL,
                (
                    lease_id, project_id, resource_type, resource_id, holder_id,
                    lease_token, float(duration_seconds),
                    project_id, resource_type, resource_id,
                ),
            )
            if cursor.rowcount != 1:
                return None

        return self.get_lease(lease_id)

    @retried_on_lock
    def renew_lease(
        self,
        *,
        project_id: str,
        resource_type: str,
        resource_id: str,
        holder_id: str,
        lease_token: str,
        duration_seconds: float = 300.0,
    ) -> Lease | None:
        """Renew an active lease if the caller holds it with the correct token.

        Returns the renewed Lease on success.
        Returns None if: no active lease, holder_id mismatch, or token mismatch.
        """

        with self._connection:
            # One conditional update: the holder, the token and an expiry not
            # yet passed on the database's clock, or nothing changes.
            cursor = self._connection.execute(
                f"""
                UPDATE leases
                SET heartbeat_at = clock_timestamp(),
                    expires_at = {fragments.clock_offset("CAST(%s AS DOUBLE PRECISION)")}
                WHERE project_id = %s
                  AND resource_type = %s
                  AND resource_id = %s
                  AND status = 'active'
                  AND holder_id = %s
                  AND lease_token = %s
                  AND expires_at >= clock_timestamp()
                """,
                (
                    float(duration_seconds), project_id, resource_type, resource_id,
                    holder_id, lease_token,
                ),
            )
            if cursor.rowcount != 1:
                # A lease whose time has passed is recorded as expired.
                self._expire_lapsed(project_id, resource_type, resource_id)
                return None
            row = self._connection.execute(
                """
                SELECT * FROM leases
                WHERE project_id = %s AND resource_type = %s AND resource_id = %s
                  AND status = 'active'
                """,
                (project_id, resource_type, resource_id),
            ).fetchone()

        return _row_to_lease(row) if row else None

    @retried_on_lock
    def release_lease(
        self,
        *,
        project_id: str,
        resource_type: str,
        resource_id: str,
        holder_id: str,
        lease_token: str,
    ) -> bool:
        """Release an active lease if the caller holds it with the correct token.

        Returns True on successful release.
        Returns False if: no active lease, holder_id mismatch, or token mismatch.
        """
        with self._connection:
            cursor = self._connection.execute(
                """
                UPDATE leases
                SET status = 'released', released_at = clock_timestamp()
                WHERE project_id = %s
                  AND resource_type = %s
                  AND resource_id = %s
                  AND status = 'active'
                  AND holder_id = %s
                  AND lease_token = %s
                """,
                (project_id, resource_type, resource_id, holder_id, lease_token),
            )
        return cursor.rowcount == 1

    def last_task_move(self, task_id: str) -> str | None:
        """The id of the task's latest transition, or ``None`` when it has none: what a change reads it from."""

        return _last_move(self._connection, task_id)

    def hold_task_for_change(
        self,
        *,
        project_id: str,
        task_id: str,
        holder_id: str,
        read: TaskAsRead,
        ignore_left_runs: bool = False,
        dry_run: bool = False,
    ) -> None:
        """Hold the task's lease for a person's change, in the transaction that writes it.

        The engine's fenced writes check the task's lease in the write's own
        transaction (``check_task_fence``); a person's change that must find
        no step running does the same with the same lease: it takes the
        task's lease here, as an engine takes it (``_INSERT_LEASE_SQL``), and
        gives it back at once, both uncommitted until the change commits.
        Refused, with ``FencedWriteError``, when another holder has the lease
        (an engine took the task since it was read), when a run of the task
        is running, or when the task is no longer as the change read it
        (``read``: its status, its step, its stored step start and its last
        transition; the tasks table keeps no version of its rows, and every
        move of a task writes a transition, ADR-0053). An engine that asks for the lease while the
        change is being written waits for it to commit, and then takes it.

        Refused too when a worker still runs a step of the task, though the
        engine that sent it is gone and the task's lease with it. A step no
        worker took, or whose worker's lease ran out, is nobody's: it is
        withdrawn with the change, so no worker takes it after
        (``withdraw_left_worker_steps``).

        ``ignore_left_runs`` passes over a run still marked running when no
        engine is on the project: the engine that ran it died, and a person
        changes its task (every change but a move) without waiting for
        another engine to settle it.

        ``dry_run`` is for a transaction that is always rolled back (a
        proposal being checked, ADR-0022): nothing is written for a hold to
        protect, so the lease is only looked at, and a worker's step is left
        to the change itself. The manager's session login reads leases, never
        changes them, and does not read ``worker_steps`` at all.

        Only inside an ``atomic`` block: the change's write must be in the
        same transaction, or nothing is held.
        """

        connection = self._connection
        if not connection._atomic:
            raise RuntimeError("hold_task_for_change runs inside the change's own transaction (atomic).")
        lease_id = f"lease-{uuid4().hex[:12]}"
        if dry_run:
            free = connection.execute(
                "SELECT 1 FROM leases WHERE project_id = %s AND resource_type = 'task' AND resource_id = %s "
                "AND status = 'active' AND expires_at >= clock_timestamp()",
                (project_id, task_id),
            ).fetchone() is None
        else:
            self._expire_lapsed(project_id, "task", task_id)
            free = connection.execute(
                _INSERT_LEASE_SQL,
                (
                    lease_id, project_id, "task", task_id, holder_id, uuid4().hex, 60.0,
                    project_id, "task", task_id,
                ),
            ).rowcount == 1
        if not free:
            raise FencedWriteError(f"Task {task_id!r} is held by an engine: a step of it is running.")
        row = connection.execute(
            "SELECT status, workflow_current_step, step_start_step, step_start_head FROM tasks WHERE id = %s",
            (task_id,),
        ).fetchone()
        if row is None:
            raise FencedWriteError(f"Task {task_id!r} is gone now, not {read.status} as it was read.")
        if row["status"] != read.status:
            raise FencedWriteError(f"Task {task_id!r} is {row['status']} now, not {read.status} as it was read.")
        if row["workflow_current_step"] != read.step:
            raise FencedWriteError(
                f"Task {task_id!r} is at step {row['workflow_current_step']!r} now, not {read.step!r} as it was read."
            )
        if (row["step_start_step"], row["step_start_head"]) != (read.step_start_step, read.step_start_head):
            raise FencedWriteError(f"Task {task_id!r} has another step start now than it was read with.")
        if _last_move(connection, task_id) != read.last_move:
            raise FencedWriteError(f"Task {task_id!r} was moved since it was read.")
        running = connection.execute(
            "SELECT id FROM runs WHERE task_id = %s AND status = 'running' LIMIT 1", (task_id,)
        ).fetchone()
        if running is not None and not (ignore_left_runs and self.get_engine_lock(project_id) is None):
            raise FencedWriteError(f"Task {task_id!r} has a step running ({running['id']}).")
        if dry_run:
            return
        withdraw_left_worker_steps(connection, task_id)
        worker = worker_running_task(connection, task_id)
        if worker is not None:
            raise FencedWriteError(
                f"a step of task {task_id!r} is still running on the worker {worker}; it ends by itself, "
                "or with `foreman worker stop` on that machine"
            )
        connection.execute(
            "UPDATE leases SET status = 'released', released_at = clock_timestamp() WHERE id = %s",
            (lease_id,),
        )

    @retried_on_lock
    def expire_leases(
        self,
        *,
        project_id: str | None = None,
        holder_id: str | None = None,
        older_than_seconds: float | None = None,
    ) -> int:
        """Mark active leases as expired based on heartbeat age or holder.

        If older_than_seconds is provided, expires leases whose heartbeat is
        older than that threshold. If holder_id is provided, only expires
        leases for that holder. If both provided, both conditions must match.

        Returns the number of leases expired.
        """
        conditions = ["status = 'active'"]
        params: list[Any] = []

        if older_than_seconds is not None:
            conditions.append(
                f"heartbeat_at < {fragments.clock_offset('-CAST(%s AS DOUBLE PRECISION)')}"
            )
            params.append(float(older_than_seconds))

        if holder_id is not None:
            conditions.append("holder_id = %s")
            params.append(holder_id)

        if project_id is not None:
            conditions.append("project_id = %s")
            params.append(project_id)

        where_clause = " AND ".join(conditions)

        with self._connection:
            cursor = self._connection.execute(
                f"""
                UPDATE leases
                SET status = 'expired'
                WHERE {where_clause}
                """,
                tuple(params),
            )
        return int(cursor.rowcount)

    def task_ids_in_use(self, project_id: str) -> set[str]:
        """Return the project's tasks that hold a live lease or have a running run.

        A task lease counts while it is active and its expiry, on the
        database's clock, has not passed: a lapsed lease is no longer anyone's
        work. A running run counts on its own, for a step whose lease is
        being taken over. With several tasks running at once (ADR-0051),
        these are the tasks whose worktrees must not be taken from them.
        """

        rows = self._connection.execute(
            """
            SELECT resource_id AS task_id FROM leases
            WHERE project_id = %s AND resource_type = 'task'
              AND status = 'active' AND expires_at >= clock_timestamp()
            UNION
            SELECT task_id FROM runs
            WHERE project_id = %s AND status = 'running' AND task_id IS NOT NULL
            """,
            (project_id, project_id),
        ).fetchall()
        return {str(row["task_id"]) for row in rows}

    def list_leases(
        self,
        *,
        project_id: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        holder_id: str | None = None,
        status: str | None = None,
    ) -> list[Lease]:
        """List leases with optional filters."""
        conditions: list[str] = []
        params: list[Any] = []

        if project_id is not None:
            conditions.append("project_id = %s")
            params.append(project_id)
        if resource_type is not None:
            conditions.append("resource_type = %s")
            params.append(resource_type)
        if resource_id is not None:
            conditions.append("resource_id = %s")
            params.append(resource_id)
        if holder_id is not None:
            conditions.append("holder_id = %s")
            params.append(holder_id)
        if status is not None:
            conditions.append("status = %s")
            params.append(status)

        sql = "SELECT * FROM leases"
        if conditions:
            sql = f"{sql} WHERE {' AND '.join(conditions)}"
        sql = f"{sql} ORDER BY acquired_at ASC"

        rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [_row_to_lease(row) for row in rows]

    def get_engine_lock(self, project_id: str) -> EngineLockView | None:
        """Return a token-free view of the project's engine lease, or None.

        This is the read side of :class:`~foreman.engine.lock.EngineLock`: it
        answers "is an engine resident on this project, whose is it, and how
        fresh is its heartbeat" without handing out the token that would let
        the reader release someone else's lock.
        """

        lease = self.get_active_lease(
            project_id=project_id,
            resource_type=ENGINE_RESOURCE_TYPE,
            resource_id=project_id,
        )
        if lease is None:
            return None
        return EngineLockView(
            project_id=lease.project_id,
            holder_id=lease.holder_id,
            acquired_at=lease.acquired_at,
            heartbeat_at=lease.heartbeat_at,
            expires_at=lease.expires_at,
        )
