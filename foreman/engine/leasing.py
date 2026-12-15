"""The leases one engine holds on the tasks it is working on.

A lease says "this engine is working on this task". ``TaskLeases`` acquires,
renews and releases them for one holder, remembers the token of each lease it
holds, and keeps a heartbeat thread per task so a lease does not expire under
a long, silent step.

The heartbeat belongs to the hold and not to any one kind of step. The
orchestrator used to renew a task's lease only while an agent streamed output
and between workflow steps. A built-in step that ran longer than the lease (a
test suite, a worktree setup command) let it lapse *after* doing its work: the
renewal that followed was refused, the engine stopped, recovery reset the
task, and the developer agent ran again, without bound. ``TaskLeaseHeartbeat``
mirrors the project engine lock (``foreman/engine/lock.py``): a daemon thread
with its own database connection renews on a timer.

A step that needs resources holds them as leases too (ADR-0051 decision 9),
one token for all of a step's: the task's heartbeat renews them with the
task's lease, and ``give_back_resources`` returns them when the step ends.

The lease rules (token, expiry) are ``foreman.domain.leases``; their rows are
``foreman.store.leases`` and, for resources, ``foreman.store.resources``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from ..domain.leases import generate_lease_token
from ..domain.models import Project, Task
from ..domain.resources import RESOURCE_LEASE_SECONDS
from ..store import ForemanStore
from .errors import LeaseLostError
from ..history.logs import log_event

# Renewals per lease lifetime; a lease survives two missed heartbeats.
_BEATS_PER_LEASE = 3
DEFAULT_TASK_LEASE_SECONDS = 300.0
HEARTBEAT_FAILURE_TOLERANCE = 3


class TaskLeaseHeartbeat:
    """Renew one task lease on a timer until stopped or refused."""

    def __init__(
        self,
        *,
        db_path: str,
        project_id: str,
        task_id: str,
        holder_id: str,
        lease_token: str,
        lease_seconds: float = DEFAULT_TASK_LEASE_SECONDS,
        interval_seconds: float | None = None,
        store_factory: Callable[[], ForemanStore] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.project_id = project_id
        self.task_id = task_id
        self.holder_id = holder_id
        self.lease_seconds = lease_seconds
        self.interval_seconds = (
            interval_seconds if interval_seconds is not None else lease_seconds / _BEATS_PER_LEASE
        )
        self._token = lease_token
        self._store_factory = store_factory or (lambda: ForemanStore(db_path))
        self._logger = logger or logging.getLogger("foreman.task_lease")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.lost = False
        #: The token of the resources the task's step holds now, renewed with
        #: the task's lease; None while it holds none.
        self.resource_token: str | None = None

    def start(self) -> None:
        if self.interval_seconds <= 0 or self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, name=f"foreman-task-lease-{self.task_id}", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop renewing. Safe to call more than once and from any thread."""

        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)

    def _loop(self) -> None:
        store: ForemanStore | None = None
        failures = 0
        try:
            store = self._store_factory()
            while not self._stop.wait(self.interval_seconds):
                try:
                    renewed = store.renew_lease(
                        project_id=self.project_id,
                        resource_type="task",
                        resource_id=self.task_id,
                        holder_id=self.holder_id,
                        lease_token=self._token,
                        duration_seconds=self.lease_seconds,
                    )
                except Exception as exc:  # noqa: BLE001 - a busy database is not a lost lease
                    failures += 1
                    log_event(
                        self._logger,
                        "task_lease.heartbeat_failed",
                        level=logging.WARNING,
                        project_id=self.project_id,
                        task_id=self.task_id,
                        attempt=failures,
                        reason=str(exc),
                    )
                    if failures >= HEARTBEAT_FAILURE_TOLERANCE:
                        self.lost = True
                        return
                    continue
                if renewed is None:
                    # Expired or taken over. The orchestrator's own renewal
                    # between steps raises LeaseLostError; this thread only
                    # stops pretending.
                    self.lost = True
                    return
                failures = 0
                self._renew_resources(store)
        finally:
            if store is not None:
                try:
                    store.close()
                except Exception:  # noqa: BLE001 - shutdown must not raise
                    pass

    def _renew_resources(self, store: ForemanStore) -> None:
        """Renew the resources the step holds, with the task's lease."""

        token = self.resource_token
        if token is None:
            return
        try:
            renewed = store.renew_resource_leases(
                task_id=self.task_id,
                holder_id=self.holder_id,
                lease_token=token,
                duration_seconds=RESOURCE_LEASE_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - the next beat tries again
            log_event(
                self._logger,
                "task_lease.resource_renew_failed",
                level=logging.WARNING,
                project_id=self.project_id,
                task_id=self.task_id,
                reason=str(exc),
            )
            return
        if renewed == 0 and self.resource_token == token:
            log_event(
                self._logger,
                "task_lease.resource_hold_lapsed",
                level=logging.WARNING,
                project_id=self.project_id,
                task_id=self.task_id,
                reason="The step's hold of its resources lapsed before it ended.",
            )


#: How often a held task lease is renewed in the background.
TASK_LEASE_HEARTBEAT_SECONDS = 20.0


class ResourceLeaseHeartbeat:
    """Renew one sprint step's resource leases on a timer until stopped."""

    def __init__(
        self,
        *,
        db_path: str,
        project_id: str,
        instance_id: str,
        holder_id: str,
        lease_token: str,
        interval_seconds: float = TASK_LEASE_HEARTBEAT_SECONDS,
        store_factory: Callable[[], ForemanStore] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.project_id = project_id
        self.instance_id = instance_id
        self.holder_id = holder_id
        self.interval_seconds = interval_seconds
        self._token = lease_token
        self._store_factory = store_factory or (lambda: ForemanStore(db_path))
        self._logger = logger or logging.getLogger("foreman.task_lease")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.interval_seconds <= 0 or self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop,
            name=f"foreman-resource-lease-{self.instance_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop renewing. Safe to call more than once and from any thread."""

        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)

    def _loop(self) -> None:
        store: ForemanStore | None = None
        try:
            store = self._store_factory()
            while not self._stop.wait(self.interval_seconds):
                try:
                    renewed = store.renew_resource_leases(
                        instance_id=self.instance_id,
                        holder_id=self.holder_id,
                        lease_token=self._token,
                        duration_seconds=RESOURCE_LEASE_SECONDS,
                    )
                except Exception as exc:  # noqa: BLE001 - the next beat tries again
                    log_event(
                        self._logger,
                        "sprint_resource_lease.renew_failed",
                        level=logging.WARNING,
                        project_id=self.project_id,
                        instance_id=self.instance_id,
                        reason=str(exc),
                    )
                    continue
                if renewed == 0:
                    return
        finally:
            if store is not None:
                try:
                    store.close()
                except Exception:  # noqa: BLE001 - shutdown must not raise
                    pass


class TaskLeases:
    """Task leases held by one engine (one ``holder_id``)."""

    def __init__(
        self,
        store: ForemanStore,
        holder_id: str,
        *,
        heartbeat_seconds: float = TASK_LEASE_HEARTBEAT_SECONDS,
    ) -> None:
        self.store = store
        self.holder_id = holder_id
        self.heartbeat_seconds = heartbeat_seconds
        self.tokens: dict[str, str] = {}
        #: The fencing number of each lease held, which every task write carries.
        self.fencing: dict[str, int] = {}
        self.heartbeats: dict[str, TaskLeaseHeartbeat] = {}
        #: The token of the resources each task's step holds now.
        self.resource_tokens: dict[str, str] = {}

    def hold_resources(self, task_id: str, token: str) -> None:
        """Remember the resources a task's step took, for its heartbeat to renew."""

        self.resource_tokens[task_id] = token
        heartbeat = self.heartbeats.get(task_id)
        if heartbeat is not None:
            heartbeat.resource_token = token

    def give_back_resources(self, task_id: str) -> int:
        """Give back the resources a task's step holds; the number given back.

        Safe to call when it holds none. A store that refuses (the database
        is gone) leaves them to lapse, as a killed engine's do.
        """

        token = self.resource_tokens.pop(task_id, None)
        heartbeat = self.heartbeats.get(task_id)
        if heartbeat is not None:
            heartbeat.resource_token = None
        if token is None:
            return 0
        try:
            return self.store.release_resource_leases(
                task_id=task_id, holder_id=self.holder_id, lease_token=token
            )
        except Exception as exc:  # noqa: BLE001 - called where the step's own error must stand
            log_event(
                logging.getLogger("foreman.task_lease"),
                "task_lease.resource_release_failed",
                level=logging.WARNING,
                task_id=task_id,
                reason=f"{exc}; the step's resources are given back when their lease lapses.",
            )
            return 0

    def holds(self, task_id: str) -> bool:
        """Whether this engine holds a lease token for the task."""

        return task_id in self.tokens

    def token_for(self, task_id: str) -> str | None:
        """Return the token of the lease held on a task, if any."""

        return self.tokens.get(task_id)

    def fencing_token_for(self, task_id: str) -> int | None:
        """The fencing number of the lease held on a task, if any."""

        return self.fencing.get(task_id)

    def acquire(self, task: Task, project: Project) -> str | None:
        """Acquire a lease on a task. Returns the lease token or None if denied."""
        token = generate_lease_token()
        lease = self.store.acquire_lease(
            project_id=project.id,
            resource_type="task",
            resource_id=task.id,
            holder_id=self.holder_id,
            lease_token=token,
        )
        if lease is None:
            return None
        self.tokens[task.id] = token
        self.fencing[task.id] = lease.fencing_token
        # Every event, run and task save this engine's store makes for the
        # task is guarded by the lease from here on, not task state alone.
        self.store.fence_task(project.id, task.id, lease.fencing_token)
        return token

    def hand_over(self, task_id: str, project_id: str, to: TaskLeases) -> bool:
        """Give the lease held on a task to ``to``, a holder of the same engine.

        The engine takes a task's lease and hands it to the place that runs
        the task, which has its own store (ADR-0051 decision 5); the place
        hands it back when it ends. The lease row does not change: only who
        in this engine carries its token, and which store fences the task's
        writes. Returns False when this one holds no lease on the task.
        """

        if to.holder_id != self.holder_id:
            raise ValueError("A lease is handed over only within one engine.")
        token = self.tokens.pop(task_id, None)
        if token is None:
            return False
        self.stop_heartbeat(task_id)
        fencing = self.fencing.pop(task_id, None)
        self.store.unfence_task(task_id)
        to.tokens[task_id] = token
        if fencing is not None:
            to.fencing[task_id] = fencing
            to.store.fence_task(project_id, task_id, fencing)
        resources = self.resource_tokens.pop(task_id, None)
        if resources is not None:
            to.resource_tokens[task_id] = resources
        return True

    def start_heartbeat(self, task: Task, project: Project, token: str) -> None:
        """Renew the lease on a timer while this engine works on the task.

        ``run_task`` starts the timer and stops it when it returns or raises,
        so the timer never outlives the work it vouches for. A step is not
        obliged to produce output, and a built-in step produces none the
        orchestrator sees, so renewal cannot depend on step activity.
        An in-memory database has one connection and no second process to
        defend against; it gets no heartbeat thread.
        """

        previous = self.heartbeats.pop(task.id, None)
        if previous is not None:
            previous.stop()
        if self.store.db_path == ":memory:" or self.heartbeat_seconds <= 0:
            return
        heartbeat = TaskLeaseHeartbeat(
            db_path=self.store.location,
            project_id=project.id,
            task_id=task.id,
            holder_id=self.holder_id,
            lease_token=token,
            interval_seconds=self.heartbeat_seconds,
        )
        heartbeat.resource_token = self.resource_tokens.get(task.id)
        heartbeat.start()
        self.heartbeats[task.id] = heartbeat

    def stop_heartbeat(self, task_id: str) -> bool:
        """Stop the timer for one task. Returns whether one was running."""

        heartbeat = self.heartbeats.pop(task_id, None)
        if heartbeat is None:
            return False
        heartbeat.stop()
        return True

    def forget(self, task_id: str) -> str | None:
        """Stop heartbeating a task and drop its token without releasing it."""

        self.stop_heartbeat(task_id)
        self.store.unfence_task(task_id)
        self.fencing.pop(task_id, None)
        return self.tokens.pop(task_id, None)

    def close(self) -> None:
        """Stop every lease heartbeat this engine started.

        Leases whose tokens are still held are left to expire on their own,
        which is what a crashed engine's leases do.
        """

        for task_id in list(self.heartbeats):
            self.stop_heartbeat(task_id)

    def release(self, task: Task, project: Project) -> None:
        """Release the lease on a task if held by this orchestrator."""
        token = self.forget(task.id)
        if token is not None:
            self.store.release_lease(
                project_id=project.id,
                resource_type="task",
                resource_id=task.id,
                holder_id=self.holder_id,
                lease_token=token,
            )

    def renew(self, task: Task, project: Project) -> bool:
        """Renew the lease on a task held by this orchestrator.

        Returns True when renewed, False when this orchestrator holds no
        token for the task. Raises ``LeaseLostError`` when the token exists
        but the store refuses the renewal, meaning the lease expired or was
        taken over: continuing would race the new holder in the same checkout.
        """
        token = self.tokens.get(task.id)
        if token is None:
            return False
        renewed = self.store.renew_lease(
            project_id=project.id,
            resource_type="task",
            resource_id=task.id,
            holder_id=self.holder_id,
            lease_token=token,
        )
        if renewed is None:
            self.forget(task.id)
            raise LeaseLostError(
                f"Lease on task {task.id!r} was lost (expired or taken over by another "
                "engine). Stopping this engine without touching the task."
            )
        return True
