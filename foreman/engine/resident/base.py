"""The resident loop: a pass, the commands, a wait, until told to stop.
"""

from __future__ import annotations

import logging
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from ...domain.errors import EngineCommandInterrupt, TaskStoppedInterrupt
from ...domain.models import (
    EVERY_BACKEND,
    EngineCommand,
    Task,
)
from ...domain.settings import places_in_force
from ...domain.start_waits import NEW_CODE
from ..limits import resolve_project_settings
from ...history.logs import get_logger, log_event
from ...notifications.delivery import NotificationDeliveryWorker
from ...notifications.policy import resolve_notification_policy
from ...runner import process
from ...runner.process import EngineShutdown
from ...store import ForemanStore
from ..ci_source import keep_tokens_from_children
from ..ci_watch import CiWatch
from ..errors import LeaseLostError, OrchestratorError, TaskExecutionError
from ..holds import hold_of
from ..lock import EngineLock
from ..orchestrator import ForemanOrchestrator
from ..results import UNUSABLE_DEFINITIONS, ProjectRunResult
from .new_code import CodeWatch, NewCode

#: How long an idle pass waits before running another pass anyway.
DEFAULT_POLL_SECONDS = 5.0


#: Backoff after a task failure, doubling per consecutive failure.
INITIAL_BACKOFF_SECONDS = 5.0


MAX_BACKOFF_SECONDS = 300.0


#: How long to wait after a backend quota ran out when the backend did not say
#: when it resets, and the bounds applied when it did. The upper bound keeps a
#: stale or malformed reset time from parking the engine for a day.
DEFAULT_QUOTA_WAIT_SECONDS = 900.0


MIN_QUOTA_WAIT_SECONDS = 60.0


MAX_QUOTA_WAIT_SECONDS = 6 * 3600.0


QUOTA_WAIT_GRACE_SECONDS = 5.0


_LOGGER = get_logger("serve")


@dataclass(slots=True)
class ServeResult:
    """Why the resident engine stopped, and with which exit code."""

    project_id: str
    #: ``once`` | ``stopped`` | ``new_code`` | ``lock_lost`` | ``error`` | ``crashed``
    stop_reason: str
    exit_code: int
    passes: int = 0
    executed_task_ids: tuple[str, ...] = ()
    blocked_task_ids: tuple[str, ...] = ()
    last_pass_reason: str | None = None
    detail: str | None = None

@dataclass(slots=True)
class _ServeLoop:
    """What one ``run`` of the resident engine keeps between its turns."""

    once: bool
    executed: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    passes: int = 0
    # Retention pruning and crash recovery belong to startup and to passes
    # that actually did something. Repeating them on every idle wake would
    # turn the lock heartbeat — which commits from another connection and so
    # bumps ``data_version`` — into a busy loop.
    maintenance_due: bool = True
    stop_reason: str = "stopped"
    exit_code: int = 0
    detail: str | None = None
    last_pass_reason: str | None = None
    idle_streak: int = 0

    def stop(self, reason: str, detail: str | None, *, exit_code: int = 0) -> None:
        self.stop_reason, self.detail, self.exit_code = reason, detail, exit_code

    def stop_if_once(self, detail: str | None) -> bool:
        """End a single pass (`--once`) here, saying why. False when serving."""

        if self.once:
            self.stop("once", detail)
        return self.once


@dataclass(slots=True)
class _Backoff:
    """Doubling backoff over consecutive task failures."""

    initial: float = INITIAL_BACKOFF_SECONDS
    maximum: float = MAX_BACKOFF_SECONDS
    failures: int = field(default=0)

    def record_failure(self) -> float:
        """Count one failure and return how long to wait before the next pass."""

        self.failures += 1
        return min(self.initial * (2 ** (self.failures - 1)), self.maximum)

    def reset(self) -> None:
        self.failures = 0


@dataclass(slots=True)
class _BackendWait:
    """One backend whose usage window is spent, and when it is tried again."""

    #: The monotonic time its steps may run again.
    back_at: float
    #: The reset time the backend gave, when it gave one.
    retry_after: str | None


def quota_wait_seconds(retry_after: str | None, *, now: datetime) -> float:
    """Return how long to wait for a backend quota reset reported as ISO 8601.

    A missing or unparseable time falls back to ``DEFAULT_QUOTA_WAIT_SECONDS``;
    a reported time is honoured with a small grace period and clamped to
    ``[MIN_QUOTA_WAIT_SECONDS, MAX_QUOTA_WAIT_SECONDS]``.
    """

    if not retry_after:
        return DEFAULT_QUOTA_WAIT_SECONDS
    try:
        reset = datetime.fromisoformat(retry_after.replace("Z", "+00:00"))
    except ValueError:
        return DEFAULT_QUOTA_WAIT_SECONDS
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    seconds = (reset - now).total_seconds() + QUOTA_WAIT_GRACE_SECONDS
    return min(max(seconds, MIN_QUOTA_WAIT_SECONDS), MAX_QUOTA_WAIT_SECONDS)


#: How often the idle wait re-reads ``store.data_version()``. Small enough that
#: work arriving from another process is picked up promptly, and cheap enough
#: that it is the only thing an idle engine does between wakes.
DATA_VERSION_TICK_SECONDS = 0.5


def _runnable_on_request(task: Task) -> bool:
    """A todo task, or one left part-way with a step to resume at."""

    return task.status == "todo" or (
        task.status == "in_progress" and bool(task.workflow_current_step)
    )


class ResidentEngineBase:
    """The loop, attaching to a project, and the engine's log."""

    def __init__(
        self,
        *,
        store: ForemanStore,
        project_id: str,
        orchestrator: ForemanOrchestrator,
        lock: EngineLock | None = None,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        logger: logging.Logger | None = None,
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
        tick_seconds: float = DATA_VERSION_TICK_SECONDS,
        utc_now: Callable[[], datetime] | None = None,
        notification_worker: NotificationDeliveryWorker | None = None,
        accepts_run_requests: bool = True,
        code_watch: CodeWatch | None = None,
        ci_watch: CiWatch | None = None,
        continues: bool = False,
    ) -> None:
        self.store = store
        self.project_id = project_id
        self.orchestrator = orchestrator
        self.lock = lock
        self.poll_seconds = max(0.0, float(poll_seconds))
        self.logger = logger if logger is not None else _LOGGER
        self._sleep = sleep or time.sleep
        self._monotonic = monotonic or time.monotonic
        self._utc_now = utc_now or (lambda: datetime.now(timezone.utc))
        self._tick_seconds = max(0.01, float(tick_seconds))
        #: Sends what the engine queued for the project's notification
        #: destinations. It runs between passes rather than inside one, so a
        #: destination that is slow or down costs the *worker* time and never
        #: a task's.
        self._notifications = (
            notification_worker
            if notification_worker is not None
            else NotificationDeliveryWorker(store, utc_now=self._utc_now)
        )
        #: Sees that the code on disk is newer than the code that runs; None
        #: for an installed Foreman, a one-shot run and most tests.
        self._code_watch = code_watch
        #: Reads what CI said of the default branch, on a thread of its own
        #: that nothing here waits for; None for a one-shot run and most tests.
        self._ci_watch = ci_watch
        #: True when this engine is the one before it, started again on newer
        #: code: what was sent to that one meanwhile was sent to this one.
        self._continues = continues
        #: The newer code whose refusal is on record already, and why.
        self._told_refusal: NewCode | None = None
        self._backoff = _Backoff()
        #: Whether the work may go on is not this engine's to remember: a
        #: user's holds are rows every process reads (ADR-0043), so a
        #: restarted engine honours them without being told.
        #: False for a one-shot `foreman run`, which ends after its pass and
        #: so cannot promise to run a task later.
        self._accepts_run_requests = accepts_run_requests
        #: Set by a `shutdown`. Ends the loop cleanly with exit code 0.
        self._stopping = False
        #: Filled by `run_task`, drained one per pass. A list rather than a
        #: single slot because two `run_task` commands are two requests: the
        #: second must not silently discard the first. Each entry keeps its
        #: command, which stays ``acknowledged`` until the task has run.
        self._run_requests: list[tuple[str, EngineCommand]] = []
        #: The request whose pass is running and whose task has not started
        #: yet, and the ids of requests closed because their task started.
        self._active_run_request: tuple[str, EngineCommand] | None = None
        #: The requests a pass with several places took while it ran, by
        #: task: each is closed when its task starts, or when the pass ends.
        self._place_requests: dict[str, tuple[str, EngineCommand]] = {}
        self._started_run_requests: set[str] = set()
        #: The backends whose usage window ran out, each with the monotonic
        #: time it is expected back and the reset time it gave (ADR-0051).
        #: Until then no step of that backend runs; other backends' steps and
        #: built-in steps go on. `foreman engine retry` lifts every wait, or a
        #: named backend's. Kept here, and published to ``backend_waits``
        #: for `foreman engine status`: a restarted engine clears what it
        #: finds there and tries the step again, which costs one refused call.
        self._backend_waits: dict[str, _BackendWait] = {}
        #: True during a pass a person asked for by name (`run_task`): their
        #: request runs the task's agent steps whatever the wait.
        self._running_on_request = False

    def run(self, *, once: bool = False) -> ServeResult:
        """Run passes until stopped. Returns why, and with which exit code.

        A shutdown signal is a requested stop from the first line logged. Once
        the loop has ended, however it did, the engine is stopping: a signal
        is then noted (``process.hold_shutdowns``), so it cannot cut short
        what is left, here or in the caller that gives back the lock.
        """

        loop = _ServeLoop(once=once)
        process.raise_shutdowns()
        try:
            self._log(
                "serve.started",
                poll_seconds=self.poll_seconds,
                once=once,
                holder_id=self.orchestrator.holder_id,
            )
            self.attach()
            if self._ci_watch is not None:
                self._ci_watch.start()
            self.orchestrator.backend_available = self._backend_available
            if not once:
                # A single pass (`--once`) ends when it ends; nothing would come
                # back for the tasks a shortened pass left.
                self.orchestrator.yield_between_tasks = self._has_something_waiting
                self.orchestrator.new_code_waits = self._new_code_is_ready
            while not self._iterate(loop):
                pass
            process.hold_shutdowns()
        except (EngineShutdown, KeyboardInterrupt) as exc:
            process.hold_shutdowns()
            if self._lock_is_lost():
                loop.stop("lock_lost", self._lock_lost_reason(), exit_code=1)
                self._log("serve.lock_lost", level=logging.ERROR, reason=loop.detail)
            else:
                # A requested stop is not a failure. The orchestrator has
                # already settled the active run as killed and left the task
                # resumable at its persisted step.
                loop.stop("stopped", str(exc))
                self._log("serve.stopping", reason=loop.detail)
            process.terminate_all(grace_seconds=2.0)
        except OrchestratorError as exc:
            process.hold_shutdowns()
            # Not task-scoped: an unknown project or an invalid project
            # configuration will not fix itself, so retrying forever would only
            # hide it. Stop and report.
            loop.stop("error", str(exc), exit_code=1)
            self._log("serve.failed", level=logging.ERROR, reason=loop.detail)
        except Exception as exc:  # noqa: BLE001 - reported with a non-zero exit, not hidden
            process.hold_shutdowns()
            # A bug in the engine. A supervisor decides from the exit code
            # whether to restart, so this must not look like a clean stop.
            loop.stop("crashed", f"{type(exc).__name__}: {exc}", exit_code=1)
            self._log(
                "serve.crashed",
                level=logging.ERROR,
                reason=loop.detail,
                traceback=traceback.format_exc(),
            )
            process.terminate_all(grace_seconds=2.0)
        finally:
            if self._ci_watch is not None:
                self._ci_watch.stop()
            self._clear_published_waits()
            self._take_late_stop(loop)
            self._log(
                "serve.stopped",
                stop_reason=loop.stop_reason,
                exit_code=loop.exit_code,
                passes=loop.passes,
                executed_task_ids=list(loop.executed),
            )

        return ServeResult(
            project_id=self.project_id,
            stop_reason=loop.stop_reason,
            exit_code=loop.exit_code,
            passes=loop.passes,
            executed_task_ids=tuple(loop.executed),
            blocked_task_ids=tuple(loop.blocked),
            last_pass_reason=loop.last_pass_reason,
            detail=loop.detail,
        )

    def _take_late_stop(self, loop: _ServeLoop) -> None:
        """A stop asked for while the loop was ending for another reason is why it ends.

        So an engine about to start again on newer code stays stopped. A
        failure stays a failure, and a stop is not said twice.
        """

        late = process.held_shutdown()
        if late is None or loop.exit_code != 0 or loop.stop_reason == "stopped":
            return
        loop.stop("stopped", str(EngineShutdown(late)))
        self._log("serve.stopping", reason=loop.detail)

    def _iterate(self, loop: _ServeLoop) -> bool:
        """One turn of the loop: commands, then a pass or a wait. True ends the loop."""

        if self._lock_is_lost():
            loop.stop("lock_lost", self._lock_lost_reason(), exit_code=1)
            self._log("serve.lock_lost", level=logging.ERROR, reason=loop.detail)
            return True

        self._drain_commands()
        self._deliver_notifications()

        if self._stopping:
            loop.stop("stopped", "Engine was shut down by command.")
            self._log("serve.stopping", reason=loop.detail)
            return True

        if not loop.once and self._new_code_is_ready(to_restart=True):
            loop.stop("new_code", "Foreman's code changed: the engine starts again with it.")
            self._log("serve.new_code", reason=loop.detail)
            self._record_project_event("engine.new_code", {"detail": loop.detail})
            return True

        self._end_backend_waits_if_due()
        loop.passes += 1
        run_request = self._take_run_request()
        if run_request is not None:
            # The request was checked when it was accepted; the task may have
            # run, or been blocked or cancelled, since.
            target = self.store.get_task(run_request[0])
            if target is None or not _runnable_on_request(target):
                self._finish_run_request(
                    run_request,
                    "completed",
                    f"Task {run_request[0]!r} was not run on request: it is "
                    f"{target.status if target else 'gone'!r} now.",
                )
                return False
            # A request to run a task does not pass a user's hold (ADR-0043).
            if hold_of(self.store, target) is not None:
                self._finish_run_request(
                    run_request,
                    "rejected",
                    f"Task {run_request[0]!r} was not run on request: it is held "
                    "(paused or blocked) now.",
                )
                return False
        return self._run_pass(loop, run_request)

    def _run_pass(
        self, loop: _ServeLoop, run_request: tuple[str, EngineCommand] | None
    ) -> bool:
        """Run one project pass and settle what it did. True ends the loop."""

        target_task_id = run_request[0] if run_request else None
        result: ProjectRunResult | None = None
        self._active_run_request = run_request
        # A person's request runs its task's agent steps whatever the wait;
        # with several places, other tasks run in that pass too, and they wait.
        self._running_on_request = run_request is not None and not self._runs_in_places()
        try:
            try:
                result = self.orchestrator.run_project(
                    self.project_id,
                    task_id=target_task_id,
                    maintenance=loop.maintenance_due,
                )
            finally:
                self._running_on_request = False
                if result is not None and result.stop_reason == "yielded":
                    # Newer code ended the pass: the requests wait for the next
                    # one, here or in the engine started again (they stay
                    # acknowledged, which it takes up).
                    self._run_requests[:0] = self._place_requests.values()
                    self._place_requests.clear()
                if self._place_requests:
                    self._finish_place_requests("the pass ended before a place was free for it.")
        except EngineCommandInterrupt as exc:
            self._finish_run_request(
                run_request,
                "completed",
                f"Task {target_task_id!r} was started and then "
                + (
                    "stopped by a user."
                    if isinstance(exc, TaskStoppedInterrupt)
                    else f"interrupted by `{exc.command.command}`."
                ),
            )
            self._settle_interrupt(exc)
            loop.maintenance_due = True
            return loop.stop_if_once(str(exc))
        except TaskExecutionError as exc:
            self._finish_run_request(
                run_request,
                "completed",
                f"Task {target_task_id!r} was run and failed: {exc.cause}",
            )
            delay = self._isolate_task_failure(exc)
            loop.blocked.append(exc.task_id)
            # A pass that isolated a failure still did its job: the task is
            # blocked with an attention turn and the engine is healthy, so a
            # cron-style `--once` exits 0.
            return self._after_failed_pass(loop, str(exc), delay)
        except LeaseLostError as exc:
            # This engine's lease on the task it was running expired or was
            # taken over. The run is already settled as killed and the task is
            # resumable; retry the project after a backoff rather than ending
            # the service.
            self._finish_run_request(
                run_request,
                "completed",
                f"Task {target_task_id!r} was started; the engine then lost "
                f"its lease on it: {exc}",
            )
            delay = self._backoff.record_failure()
            self._log(
                "serve.task_lease_lost",
                level=logging.WARNING,
                reason=str(exc),
                backoff_seconds=delay,
            )
            return self._after_failed_pass(loop, str(exc), delay)
        except OrchestratorError as exc:
            # Ordered last of the OrchestratorError family: the two subclasses
            # above are handled on their own terms, and QuotaPauseError never
            # reaches here because run_project turns it into a
            # `quota_exhausted` result. A *targeted* run that cannot even start
            # is about that one task (it was leased away, or it moved) rather
            # than about the project, so isolating it keeps a bad `run_task`
            # from ending the service. Anything else still ends it.
            if target_task_id is None:
                raise
            self._finish_run_request(
                run_request,
                "rejected",
                f"Task {target_task_id!r} could not be started: {exc}",
            )
            delay = self._isolate_task_failure(TaskExecutionError(target_task_id, exc))
            loop.blocked.append(target_task_id)
            return self._after_failed_pass(loop, str(exc), delay)
        return self._after_pass(loop, run_request, result)

    def _after_failed_pass(self, loop: _ServeLoop, detail: str, delay: float) -> bool:
        """A pass that ended in a task's failure: wait it out, or end a single pass."""

        loop.maintenance_due = True
        if loop.stop_if_once(detail):
            return True
        self._wait(delay)
        return False

    def _after_pass(
        self,
        loop: _ServeLoop,
        run_request: tuple[str, EngineCommand] | None,
        result: ProjectRunResult,
    ) -> bool:
        """Record a finished pass, then wait for the quota, for a change, or not at all."""

        if (
            run_request is not None
            and result.stop_reason == "yielded"
            and run_request[1].id not in self._started_run_requests
            and run_request[0] not in result.executed_task_ids
        ):
            # Newer code ended the pass before a place was free for it.
            self._active_run_request = None
            self._run_requests.insert(0, run_request)
        elif run_request is not None:
            target_task_id = run_request[0]
            ran = target_task_id in result.executed_task_ids
            self._finish_run_request(
                run_request,
                "completed",
                (
                    f"Task {target_task_id!r} was run"
                    if ran
                    else f"Task {target_task_id!r} was not run"
                )
                + f"; the pass ended with {result.stop_reason!r}."
                + (f" {result.detail}" if result.detail and not ran else ""),
            )
        loop.executed.extend(result.executed_task_ids)
        loop.blocked.extend(result.blocked_task_ids)
        loop.last_pass_reason = result.stop_reason
        self._backoff.reset()
        did_work = bool(result.executed_task_ids)
        loop.idle_streak = 0 if did_work else loop.idle_streak + 1
        # The transition into idleness is worth narrating once; a second
        # consecutive empty pass is routine and stays at DEBUG so an idle
        # service does not fill its own log.
        self._log_pass(
            result,
            level=logging.INFO if loop.idle_streak <= 1 else logging.DEBUG,
        )

        if result.stop_reason == "quota_exhausted":
            # One backend's usage window is spent. The task kept its resume
            # point; no step of that backend will succeed before the reset.
            # Until then the passes run the steps of other backends and the
            # built-in ones (tests, merge, done), and the engine waits for the
            # reset or for a change (ADR-0051).
            backend = result.backend or EVERY_BACKEND
            delay = self._hold_backend(backend, result)
            self._log(
                "serve.quota_exhausted",
                level=logging.WARNING,
                backend=backend,
                retry_after=result.retry_after,
                wait_seconds=delay,
                detail=result.detail,
                retry_now=(
                    "foreman engine retry"
                    if backend == EVERY_BACKEND
                    else f"foreman engine retry --backend {backend}"
                ),
            )
            loop.maintenance_due = False
            if loop.stop_if_once(result.detail):
                return True
            # No wait yet: a task whose next step is another backend's, or a
            # built-in, may be ready now, and the next pass runs it. It waits
            # when idle.
            return False

        # Stored roles or workflows keep the project from running. The pass told
        # a person; the engine stays up and looks again as an idle one does.
        held = result.stop_reason == UNUSABLE_DEFINITIONS
        if loop.once:
            loop.stop("once", result.detail if held else None, exit_code=1 if held else 0)
            return True

        # A pass that was held may not have done its housekeeping yet.
        loop.maintenance_due = did_work or held
        if not did_work:
            self._log(
                "serve.idle",
                level=logging.INFO if loop.idle_streak == 1 else logging.DEBUG,
                stop_reason=result.stop_reason,
            )
            if self._backend_waits:
                self._wait_for_backends_or_change()
            else:
                self._wait_for_change(self.poll_seconds)
        return False

    def _backend_available(self, backend: str) -> bool:
        """Whether a step of ``backend`` may run now: its window is not spent, or a person asked."""

        if self._running_on_request:
            return True
        return backend not in self._backend_waits and EVERY_BACKEND not in self._backend_waits

    def _hold_backend(self, backend: str, result: ProjectRunResult) -> float:
        """Hold ``backend``'s steps until its reported reset. Returns the wait in seconds."""

        now = self._utc_now()
        delay = quota_wait_seconds(result.retry_after, now=now)
        self._backend_waits[backend] = _BackendWait(
            back_at=self._monotonic() + delay, retry_after=result.retry_after
        )
        until = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)) + timedelta(
            seconds=delay
        )
        wait = self.store.set_backend_wait(
            project_id=self.project_id,
            backend=backend,
            holder_id=self.orchestrator.holder_id,
            until_at=until.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            retry_after=result.retry_after,
            detail=result.detail or "",
        )
        self._record_project_event(
            "engine.usage_window_spent",
            {
                "backend": backend,
                "until": wait.until_at,
                "retry_after": result.retry_after,
                "detail": wait.detail,
            },
        )
        return delay

    def _end_backend_waits_if_due(self) -> None:
        """Lift each backend's wait whose reset time has come."""

        now = self._monotonic()
        for backend, wait in list(self._backend_waits.items()):
            if now >= wait.back_at:
                self._lift_backend_waits("serve.quota_wait_over", backend=backend)

    def _lift_backend_waits(
        self, event: str, *, backend: str | None = None, **fields: object
    ) -> list[str]:
        """Let a backend's steps run again, or every backend's when none is named.

        Returns the backends whose wait was lifted, empty when there was none.
        """

        lifted = sorted(
            name for name in self._backend_waits if backend is None or name == backend
        )
        for name in lifted:
            wait = self._backend_waits.pop(name)
            self.store.clear_backend_waits(self.project_id, backend=name)
            self._log(event, backend=name, retry_after=wait.retry_after, **fields)
            self._record_project_event(
                "engine.usage_window_back",
                {
                    "backend": name,
                    # A person's retry names who asked; a reset that came has no one.
                    "requested_by": fields.get("requested_by"),
                    "reason": "retry" if "requested_by" in fields else "reset",
                },
            )
        return lifted

    def _new_code_is_ready(self, *, to_restart: bool = False) -> bool:
        """Whether newer code is on disk and would start. One that would not is said once."""

        found = self._code_watch.look(to_restart=to_restart) if self._code_watch is not None else None
        if found is None:
            return False
        if not found.ready and found != self._told_refusal:
            self._told_refusal = found
            reason = (
                "Foreman's code changed and the engine cannot start with it, so it goes on "
                f"with the code it has. The new code says: {found.refusal}"
            )
            self._log("serve.new_code_refused", level=logging.WARNING, reason=reason)
            project = self.store.get_project(self.project_id)
            self._record_project_event(
                "engine.attention_needed",
                {
                    "trigger": "new_code_refused",
                    "task_id": None,
                    "reason": reason,
                    "notify": resolve_notification_policy(project),
                },
            )
        return found.ready

    def _record_project_event(self, event_type: str, payload: dict[str, object]) -> None:
        """Keep what the engine did on the project's record, which also tells the pages.

        Best effort: a lost trace must not stop the engine.
        """

        try:
            self.orchestrator.record_engine_event(
                project_id=self.project_id, event_type=event_type, payload=dict(payload)
            )
        except Exception as exc:  # noqa: BLE001 - logged; the engine goes on
            self._log("serve.event_not_recorded", level=logging.WARNING, reason=str(exc))

    def _clear_published_waits(self) -> None:
        """Remove this project's published waits: an engine that stops keeps none.

        Best effort: it runs as the engine stops, perhaps because the
        database failed, and a starting engine clears them anyway.
        """

        self._backend_waits.clear()
        try:
            self.store.clear_backend_waits(self.project_id)
            self.store.clear_start_waits(self.project_id, reason=NEW_CODE)
        except Exception as exc:  # noqa: BLE001 - logged; the stop goes on
            self._log("serve.published_waits_not_cleared", level=logging.WARNING, reason=str(exc))

    def _wait_for_backends_or_change(self) -> None:
        """Wait until the first spent usage window resets, or until the project changes.

        A change (a person approves a merge, a command arrives) wakes the
        engine for a pass that runs the steps of the other backends.
        """

        if not self._backend_waits:
            return
        remaining = min(wait.back_at for wait in self._backend_waits.values()) - self._monotonic()
        if remaining > 0:
            self._wait_for_change(remaining)

    def _deliver_notifications(self) -> None:
        """Send whatever notifications are due for this project.

        Called once per iteration, which means after every pass and on every
        idle wake -- so a retry that came due while the engine had nothing to
        do is still sent. A resident engine is the only thing that runs often
        enough to work a backoff schedule; a one-shot ``foreman run`` drains
        once at exit and leaves the rest to the next engine that runs.
        """

        result = self._notifications.drain(self.project_id)
        if result.did_work:
            self._log(
                "serve.notifications",
                level=logging.INFO if result.failed else logging.DEBUG,
                attempted=result.attempted,
                delivered=result.delivered,
                retrying=result.retrying,
                failed=result.failed,
            )

    def attach(self) -> None:
        """Become the engine that answers this project's commands.

        Called by :meth:`run`, and by a one-shot `foreman run`, which holds the
        project lock for its pass and so is the only process that can act on a
        `shutdown` or a `steer_task` sent while it works.
        """

        # Before the first step: no agent's code is given a project's token.
        keep_tokens_from_children(self.store)
        # This engine is the one that just took the lock, so it owns the
        # decision about commands addressed to the engine that was not there.
        self.orchestrator.command_poll = self._poll_commands
        # A pass with several places (ADR-0051) reads the commands in this
        # thread for every task it runs, and hands back what it cannot settle.
        self.orchestrator.place_commands = self._poll_commands_of_places
        self.orchestrator.settle_place_interrupt = self._settle_interrupt
        self.orchestrator.isolate_place_failure = self._isolate_place_failure
        if self._accepts_run_requests:
            self.orchestrator.take_run_request = self._take_place_run_request
        self._reject_stale_commands(pending=not self._continues)
        # The waits an engine before this one published are not this one's:
        # it tries every backend again (one refused call where a window is
        # still spent), and runs the newer code tasks waited for.
        self.store.clear_backend_waits(self.project_id)
        self.store.clear_start_waits(self.project_id, reason=NEW_CODE)

    def settle_interrupt(self, interrupt: EngineCommandInterrupt) -> None:
        """Finish the command that stopped a step run outside :meth:`run`."""

        self._settle_interrupt(interrupt)

    def _isolate_task_failure(self, exc: TaskExecutionError) -> float:
        """Park the failed task, raise attention, and return the backoff delay."""

        reason = str(exc.cause) or repr(exc.cause)
        delay = self._backoff.record_failure()
        try:
            self.orchestrator.block_task_for_error(exc.task_id, reason)
        except Exception as block_error:  # noqa: BLE001 - reported, never fatal
            self._log(
                "serve.task_block_failed",
                level=logging.ERROR,
                task_id=exc.task_id,
                reason=str(block_error),
            )
        self._log(
            "serve.task_failed",
            level=logging.ERROR,
            task_id=exc.task_id,
            reason=reason,
            error_type=type(exc.cause).__name__,
            consecutive_failures=self._backoff.failures,
            backoff_seconds=delay,
        )
        return delay

    def _runs_in_places(self) -> bool:
        """Whether the project's pass runs several tasks at once (ADR-0051)."""

        project = self.store.get_project(self.project_id)
        return project is not None and places_in_force(resolve_project_settings(project)) > 1

    def _isolate_place_failure(self, exc: TaskExecutionError) -> None:
        """Block a task whose place failed; the other places go on, so no backoff is waited."""

        self._isolate_task_failure(exc)

    def _lock_is_lost(self) -> bool:
        return self.lock is not None and self.lock.lost

    def _lock_lost_reason(self) -> str:
        if self.lock is None:
            return "Engine lock was lost."
        return self.lock.lost_reason or "Engine lock was lost."

    def _log_pass(self, result: ProjectRunResult, *, level: int = logging.INFO) -> None:
        self._log(
            "serve.pass_completed",
            level=level,
            stop_reason=result.stop_reason,
            executed_task_ids=list(result.executed_task_ids),
            blocked_task_ids=list(result.blocked_task_ids),
        )

    def _log(self, event: str, *, level: int = logging.INFO, **fields: object) -> None:
        log_event(
            self.logger,
            event,
            level=level,
            project_id=self.project_id,
            **fields,
        )
