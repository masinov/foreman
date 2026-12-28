"""Workers, the steps sent to them and the events they send back (ADR-0047 section 4)."""

from __future__ import annotations

from typing import Any, Sequence

from ..domain.gateway import USAGE_FIELDS, ModelUsage
from ..domain.workers import Worker, WorkerStep, WorkerStepEvent
from .base import StoreBase
from .rows import _json_dumps, _load_json_dict, _load_json_list
from .workflow_instances import ROW_INSTANCE_SQL


def _row_to_worker(row: Any) -> Worker:
    return Worker(
        id=row["id"],
        name=row["name"],
        labels=_load_json_list(row["labels_json"]),
        project_ids=_load_json_list(row["project_ids_json"]),
        enrol_hash=row["enrol_hash"],
        enrol_expires_at=row["enrol_expires_at"],
        credential_hash=row["credential_hash"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        enrolled_at=row["enrolled_at"],
        last_seen_at=row["last_seen_at"],
        revoked_at=row["revoked_at"],
        self_update=_load_json_dict(row["self_update_json"]),
    )


def _row_to_worker_step(row: Any) -> WorkerStep:
    return WorkerStep(
        id=row["id"],
        project_id=row["project_id"],
        task_id=row["task_id"],
        backend=row["backend"],
        config=_load_json_dict(row["config_json"]),
        labels=_load_json_list(row["labels_json"]),
        pinned_worker_id=row["pinned_worker_id"],
        state=row["state"],
        worker_id=row["worker_id"],
        fencing=int(row["fencing"]),
        step_token_hash=row["step_token_hash"],
        gateway_token_hash=row["gateway_token_hash"],
        lease_expires_at=row["lease_expires_at"],
        last_event_seq=int(row["last_event_seq"]),
        result=_load_json_dict(row["result_json"]),
        created_at=row["created_at"],
        acquired_at=row["acquired_at"],
        finished_at=row["finished_at"],
        instance_id=row["instance_id"] if "instance_id" in row.keys() else None,
    )


def withdraw_left_worker_steps(connection: Any, task_id: str) -> None:
    """Cancel the task's worker steps that nobody runs, for a change that found no engine on the task.

    A step still waiting for a worker, or whose worker's lease has run out on
    the database's clock, was left by an engine that is gone: no engine will
    read what comes of it. It is closed as :meth:`WorkerStore.close_worker_step`
    closes one, so that no worker takes it later, and a worker that comes back
    is told to stop. In the caller's transaction, under the task's lease.
    """

    rows = connection.execute(
        "UPDATE worker_steps SET state = 'cancelled', finished_at = clock_timestamp(), "
        "config_json = '{}', gateway_token_hash = NULL "
        "WHERE task_id = %s AND (state = 'queued' "
        "OR (state = 'running' AND lease_expires_at < clock_timestamp())) RETURNING id",
        (task_id,),
    ).fetchall()
    if rows:
        connection.execute(
            "DELETE FROM worker_step_events WHERE step_id = ANY(%s)", ([row["id"] for row in rows],)
        )


def worker_running_task(connection: Any, task_id: str) -> str | None:
    """The name of the worker that runs a step of the task now, its lease not run out, or ``None``."""

    row = connection.execute(
        "SELECT COALESCE(w.name, s.worker_id, s.id) AS name FROM worker_steps s "
        "LEFT JOIN workers w ON w.id = s.worker_id "
        "WHERE s.task_id = %s AND s.state = 'running' "
        "AND (s.lease_expires_at IS NULL OR s.lease_expires_at >= clock_timestamp()) "
        "ORDER BY s.acquired_at DESC NULLS LAST LIMIT 1",
        (task_id,),
    ).fetchone()
    return str(row["name"]) if row is not None else None


class WorkerStore(StoreBase):
    """Workers and the steps sent to them."""

    # Workers ----------------------------------------------------------------

    def save_worker(self, worker: Worker) -> Worker:
        """Insert a worker. A name already taken raises the store's integrity error."""

        def _insert(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO workers (
                    id, name, labels_json, project_ids_json, enrol_hash, enrol_expires_at,
                    credential_hash, created_by, created_at, enrolled_at, last_seen_at, revoked_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    worker.id,
                    worker.name,
                    _json_dumps(worker.labels),
                    _json_dumps(worker.project_ids),
                    worker.enrol_hash,
                    worker.enrol_expires_at,
                    worker.credential_hash,
                    worker.created_by,
                    worker.created_at,
                    worker.enrolled_at,
                    worker.last_seen_at,
                    worker.revoked_at,
                ),
            )

        self._write(_insert)
        return worker

    def _one_worker(self, where: str, value: str) -> Worker | None:
        row = self._connection.execute(
            f"SELECT * FROM workers WHERE {where} = %s", (value,)  # noqa: S608 - a fixed column name
        ).fetchone()
        return _row_to_worker(row) if row else None

    def get_worker(self, worker_id: str) -> Worker | None:
        return self._one_worker("id", worker_id)

    def get_worker_by_name(self, name: str) -> Worker | None:
        return self._one_worker("name", name)

    def worker_by_enrol_hash(self, enrol_hash: str) -> Worker | None:
        return self._one_worker("enrol_hash", enrol_hash)

    def worker_by_credential_hash(self, credential_hash: str) -> Worker | None:
        return self._one_worker("credential_hash", credential_hash)

    def list_workers(self) -> list[Worker]:
        rows = self._connection.execute("SELECT * FROM workers ORDER BY name").fetchall()
        return [_row_to_worker(row) for row in rows]

    def enrol_worker(self, worker_id: str, *, enrol_hash: str, credential_hash: str, at: str) -> bool:
        """Exchange the one-time token for the worker's credential; once only."""

        def _enrol(connection: Any) -> int:
            return connection.execute(
                "UPDATE workers SET credential_hash = %s, enrolled_at = %s, enrol_hash = NULL, "
                "enrol_expires_at = NULL WHERE id = %s AND enrol_hash = %s AND revoked_at IS NULL",
                (credential_hash, at, worker_id, enrol_hash),
            ).rowcount

        return self._write(_enrol) > 0

    def touch_worker(self, worker_id: str, at: str, *, unless_seen_since: str | None = None) -> None:
        """Note that the worker was seen ``at``.

        With ``unless_seen_since``, a worker already seen since then is left
        as it is, so a worker that calls every second is not a write every
        second.
        """

        if unless_seen_since is None:
            self._write(
                lambda connection: connection.execute(
                    "UPDATE workers SET last_seen_at = %s WHERE id = %s", (at, worker_id)
                )
            )
            return
        self._write(
            lambda connection: connection.execute(
                "UPDATE workers SET last_seen_at = %s WHERE id = %s "
                "AND (last_seen_at IS NULL OR last_seen_at < %s)",
                (at, worker_id, unless_seen_since),
            )
        )

    def record_worker_self_update(self, worker_id: str, report: dict[str, Any]) -> None:
        """Keep what the worker last said of updating itself, in place of what it said before."""

        self._write(
            lambda connection: connection.execute(
                "UPDATE workers SET self_update_json = %s WHERE id = %s",
                (_json_dumps(report), worker_id),
            )
        )

    def revoke_worker(self, worker_id: str, at: str) -> None:
        """End a worker: its credential, its enrol token, the steps it holds and its resources."""

        def _revoke(connection: Any) -> None:
            connection.execute(
                "UPDATE workers SET revoked_at = COALESCE(revoked_at, %s), credential_hash = NULL, "
                "enrol_hash = NULL, enrol_expires_at = NULL WHERE id = %s",
                (at, worker_id),
            )
            connection.execute(
                "UPDATE worker_steps SET state = 'lost', fencing = fencing + 1, "
                "step_token_hash = NULL, gateway_token_hash = NULL, finished_at = %s "
                "WHERE worker_id = %s AND state = 'running'",
                (at, worker_id),
            )
            # Its machine's resources (ADR-0051 decision 9) go with it.
            connection.execute("DELETE FROM resources WHERE worker_id = %s", (worker_id,))

        self._write(_revoke)

    # Steps ------------------------------------------------------------------

    def queue_worker_step(self, step: WorkerStep) -> WorkerStep:
        """Queue ``step`` for a worker.

        A task's step carries its task's instance, read from the task when
        the step names none; a sprint's step names its sprint's instance and
        no task. ``step.instance_id`` is set to the one written.
        """

        def _insert(connection: Any) -> None:
            written = connection.execute(
                f"""
                INSERT INTO worker_steps (
                    id, project_id, task_id, backend, config_json, labels_json,
                    pinned_worker_id, state, created_at, instance_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'queued', %s, {ROW_INSTANCE_SQL})
                RETURNING instance_id
                """,
                (
                    step.id,
                    step.project_id,
                    step.task_id,
                    step.backend,
                    _json_dumps(step.config),
                    _json_dumps(step.labels),
                    step.pinned_worker_id,
                    step.created_at,
                    step.instance_id,
                    step.task_id,
                ),
            ).fetchone()
            step.instance_id = written["instance_id"]

        self._write(_insert)
        return step

    def get_worker_step(self, step_id: str) -> WorkerStep | None:
        row = self._connection.execute(
            "SELECT * FROM worker_steps WHERE id = %s", (step_id,)
        ).fetchone()
        return _row_to_worker_step(row) if row else None

    def worker_step_by_token_hash(self, token_hash: str) -> WorkerStep | None:
        row = self._connection.execute(
            "SELECT * FROM worker_steps WHERE step_token_hash = %s", (token_hash,)
        ).fetchone()
        return _row_to_worker_step(row) if row else None

    def worker_step_by_gateway_hash(self, token_hash: str) -> WorkerStep | None:
        """The running step a gateway credential is for."""

        row = self._connection.execute(
            "SELECT * FROM worker_steps WHERE gateway_token_hash = %s AND state = 'running'",
            (token_hash,),
        ).fetchone()
        return _row_to_worker_step(row) if row else None

    def queued_worker_steps(self, worker_id: str) -> list[WorkerStep]:
        """The steps waiting that this worker is not kept from, oldest first."""

        rows = self._connection.execute(
            "SELECT * FROM worker_steps WHERE state = 'queued' "
            "AND (pinned_worker_id IS NULL OR pinned_worker_id = %s) ORDER BY created_at, id",
            (worker_id,),
        ).fetchall()
        return [_row_to_worker_step(row) for row in rows]

    def running_worker_steps(self) -> list[WorkerStep]:
        """The steps a worker holds now, the latest taken first."""

        rows = self._connection.execute(
            "SELECT * FROM worker_steps WHERE state = 'running' "
            "ORDER BY acquired_at DESC NULLS LAST, id"
        ).fetchall()
        return [_row_to_worker_step(row) for row in rows]

    def waiting_worker_steps(self, project_id: str) -> list[WorkerStep]:
        """The steps of a project sent to a worker that none has taken yet, oldest first."""

        rows = self._connection.execute(
            "SELECT * FROM worker_steps WHERE state = 'queued' AND project_id = %s ORDER BY created_at, id",
            (project_id,),
        ).fetchall()
        return [_row_to_worker_step(row) for row in rows]

    def last_worker_of_task(self, task_id: str) -> str | None:
        """The worker the task's latest step ran on, if it can still take one."""

        row = self._connection.execute(
            "SELECT s.worker_id FROM worker_steps s JOIN workers w ON w.id = s.worker_id "
            "WHERE s.task_id = %s AND w.revoked_at IS NULL "
            "ORDER BY s.acquired_at DESC NULLS LAST LIMIT 1",
            (task_id,),
        ).fetchone()
        return row[0] if row else None

    def running_worker_of_task(self, task_id: str) -> str | None:
        """The worker a step of the task runs on now, if one does."""

        row = self._connection.execute(
            "SELECT worker_id FROM worker_steps WHERE task_id = %s AND state = 'running' "
            "AND worker_id IS NOT NULL ORDER BY acquired_at DESC NULLS LAST LIMIT 1",
            (task_id,),
        ).fetchone()
        return row[0] if row else None

    def worker_running_task(self, task_id: str) -> str | None:
        """The name of the worker that runs a step of the task now, its lease not run out, if one does."""

        return worker_running_task(self._connection, task_id)

    def acquire_worker_step(
        self,
        step_id: str,
        *,
        worker_id: str,
        token_hash: str,
        lease_expires_at: str,
        at: str,
        gateway_token_hash: str | None = None,
    ) -> WorkerStep | None:
        """Give a waiting step to one worker; ``None`` when another took it first."""

        def _acquire(connection: Any) -> Any:
            return connection.execute(
                "UPDATE worker_steps SET state = 'running', worker_id = %s, fencing = fencing + 1, "
                "step_token_hash = %s, gateway_token_hash = %s, lease_expires_at = %s, "
                "acquired_at = %s WHERE id = %s AND state = 'queued' "
                "AND (pinned_worker_id IS NULL OR pinned_worker_id = %s) RETURNING *",
                (worker_id, token_hash, gateway_token_hash, lease_expires_at, at, step_id, worker_id),
            ).fetchone()

        row = self._write(_acquire)
        return _row_to_worker_step(row) if row else None

    def renew_worker_step(self, step_id: str, *, fencing: int, lease_expires_at: str) -> bool:
        def _renew(connection: Any) -> int:
            return connection.execute(
                "UPDATE worker_steps SET lease_expires_at = %s "
                "WHERE id = %s AND state = 'running' AND fencing = %s",
                (lease_expires_at, step_id, fencing),
            ).rowcount

        return self._write(_renew) > 0

    def append_worker_step_events(
        self, step_id: str, *, fencing: int, events: Sequence[WorkerStepEvent]
    ) -> int | None:
        """Keep a batch of a running step's events; the last number now held.

        Events are numbered from 1 with no gaps. One already held is skipped,
        so a batch sent again after a lost answer changes nothing; one that
        would leave a gap is not taken, and the number returned tells the
        worker where to send from. ``None`` when the step is not this
        holder's any more.
        """

        def _append(connection: Any) -> int | None:
            row = connection.execute(
                "SELECT last_event_seq FROM worker_steps "
                "WHERE id = %s AND state = 'running' AND fencing = %s FOR UPDATE",
                (step_id, fencing),
            ).fetchone()
            if row is None:
                return None
            last = int(row[0])
            for event in sorted(events, key=lambda item: item.seq):
                if event.seq != last + 1:
                    if event.seq <= last:
                        continue
                    break
                connection.execute(
                    "INSERT INTO worker_step_events (step_id, seq, event_type, payload_json, timestamp) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (step_id, event.seq, event.event_type, _json_dumps(event.payload), event.timestamp),
                )
                last = event.seq
            connection.execute(
                "UPDATE worker_steps SET last_event_seq = %s WHERE id = %s", (last, step_id)
            )
            return last

        return self._write(_append)

    def worker_step_events_after(self, step_id: str, seq: int) -> list[WorkerStepEvent]:
        rows = self._connection.execute(
            "SELECT seq, event_type, payload_json, timestamp FROM worker_step_events "
            "WHERE step_id = %s AND seq > %s ORDER BY seq",
            (step_id, seq),
        ).fetchall()
        return [
            WorkerStepEvent(
                seq=int(row["seq"]),
                event_type=row["event_type"],
                payload=_load_json_dict(row["payload_json"]),
                timestamp=row["timestamp"],
            )
            for row in rows
        ]

    def finish_worker_step(
        self, step_id: str, *, fencing: int, result: dict[str, Any], at: str
    ) -> bool:
        def _finish(connection: Any) -> int:
            return connection.execute(
                "UPDATE worker_steps SET state = 'finished', result_json = %s, finished_at = %s, "
                "step_token_hash = NULL, gateway_token_hash = NULL WHERE id = %s AND state = 'running' AND fencing = %s",
                (_json_dumps(result), at, step_id, fencing),
            ).rowcount

        return self._write(_finish) > 0

    def lose_worker_step(
        self, step_id: str, *, fencing: int, at: str, result: dict[str, Any] | None = None
    ) -> bool:
        """Declare a running step lost: whatever still carries its number is refused.

        ``result`` is why, when the server ended it itself (``EVENTS_REFUSED``).
        """

        def _lose(connection: Any) -> int:
            return connection.execute(
                "UPDATE worker_steps SET state = 'lost', fencing = fencing + 1, finished_at = %s, "
                "result_json = %s, step_token_hash = NULL, gateway_token_hash = NULL "
                "WHERE id = %s AND state = 'running' AND fencing = %s",
                (at, _json_dumps(result or {}), step_id, fencing),
            ).rowcount

        return self._write(_lose) > 0

    def close_worker_step(self, step_id: str, at: str) -> None:
        """The server is done with a step: nothing of what it ran with is kept.

        A step still waiting or running is cancelled; its worker learns it at
        its next renewal. The events were the engine's to read and are its
        own records now, and the configuration can hold what a step may not
        leave behind.
        """

        def _close(connection: Any) -> None:
            connection.execute(
                "UPDATE worker_steps SET state = 'cancelled', finished_at = %s "
                "WHERE id = %s AND state IN ('queued', 'running')",
                (at, step_id),
            )
            connection.execute(
                "UPDATE worker_steps SET config_json = '{}', gateway_token_hash = NULL "
                "WHERE id = %s",
                (step_id,),
            )
            connection.execute("DELETE FROM worker_step_events WHERE step_id = %s", (step_id,))

        self._write(_close)

    def close_instance_worker_steps(self, instance_id: str, at: str) -> int:
        """Cancel any queued or running worker steps an earlier engine left for a sprint instance."""

        def _close(connection: Any) -> int:
            rows = connection.execute(
                "UPDATE worker_steps SET state = 'cancelled', finished_at = %s, "
                "config_json = '{}', gateway_token_hash = NULL "
                "WHERE task_id IS NULL AND instance_id = %s AND state IN ('queued', 'running') "
                "RETURNING id",
                (at, instance_id),
            ).fetchall()
            if rows:
                step_ids = [row["id"] for row in rows]
                connection.execute(
                    "DELETE FROM worker_step_events WHERE step_id = ANY(%s)", (step_ids,)
                )
            return len(rows)

        return self._write(_close)

    # The gateway's counts ---------------------------------------------------

    def add_gateway_usage(
        self,
        *,
        step_id: str,
        project_id: str,
        task_id: str | None,
        provider: str,
        usage: ModelUsage,
        at: str,
    ) -> None:
        """Add one answer's tokens to its step's count for that model.

        The count carries its step's workflow instance: a sprint's step has
        no task, and its count belongs to the instance.
        """

        def _add(connection: Any) -> None:
            connection.execute(
                "INSERT INTO gateway_usage (step_id, provider, model, project_id, task_id, requests, "
                "input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens, "
                "first_at, last_at, instance_id) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, "
                "(SELECT instance_id FROM worker_steps WHERE id = %s)) "
                "ON CONFLICT (step_id, provider, model) DO UPDATE SET "
                "requests = gateway_usage.requests + 1, "
                + ", ".join(
                    f"{name} = gateway_usage.{name} + EXCLUDED.{name}" for name in USAGE_FIELDS
                )
                + ", last_at = EXCLUDED.last_at",
                (
                    step_id,
                    provider,
                    usage.model,
                    project_id,
                    task_id,
                    *(getattr(usage, name) for name in USAGE_FIELDS),
                    at,
                    at,
                    step_id,
                ),
            )

        self._write(_add)

    def gateway_usage_by_task(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """The gateway's counts for each task and model, the latest first.

        The steps of a sprint's workflow instance have no task: their counts
        are listed by the sprint (``sprint_id``, ``task_id`` None).
        """

        sums = ", ".join(f"SUM(u.{name}) AS {name}" for name in USAGE_FIELDS)
        rows = self._connection.execute(
            "SELECT u.project_id, u.task_id, t.task_key, COALESCE(t.title, s.title) AS title, "
            "CASE WHEN u.task_id IS NULL THEN i.owner_id END AS sprint_id, u.provider, u.model, "
            f"SUM(u.requests) AS requests, {sums}, COUNT(DISTINCT u.step_id) AS steps, "
            "MAX(u.last_at) AS last_at FROM gateway_usage u "
            "LEFT JOIN tasks t ON t.id = u.task_id "
            "LEFT JOIN workflow_instances i ON i.id = u.instance_id AND u.task_id IS NULL "
            "LEFT JOIN sprints s ON s.id = i.owner_id AND i.owner_kind = 'sprint' "
            "WHERE (t.id IS NOT NULL OR i.owner_kind = 'sprint') "
            + ("AND u.project_id = %s " if project_id else "")
            + "GROUP BY u.project_id, u.task_id, t.task_key, t.title, s.title, i.owner_id, "
            "u.provider, u.model "
            "ORDER BY MAX(u.last_at) DESC, u.task_id, u.model",
            (project_id,) if project_id else (),
        ).fetchall()
        return [
            {
                "project_id": row["project_id"],
                "task_id": row["task_id"],
                "task_key": row["task_key"],
                "sprint_id": row["sprint_id"],
                "title": row["title"],
                "provider": row["provider"],
                "model": row["model"],
                "requests": int(row["requests"]),
                "steps": int(row["steps"]),
                **{name: int(row[name]) for name in USAGE_FIELDS},
                "last_at": row["last_at"],
            }
            for row in rows
        ]
