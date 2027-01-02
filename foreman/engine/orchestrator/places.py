"""Several tasks of a project at once: the places of one pass (ADR-0051 decision 5).

A project whose ``parallel_tasks`` (cut to the host's ``max_parallel_tasks``)
is above 1 runs its pass here. The pass is a scheduler in the engine's main
thread: it fills free places with the tasks the selector allows
(``TaskSelector.select_for_places``), each place a thread that runs one task
to its end or its stop, and ends when no place runs and nothing more can
start. With one place the pass is ``ProjectPass``'s loop, unchanged.

What the threads share, and how each is kept safe:

- **The store.** A place has its own: its own orchestrator, built by
  ``open_place`` on a new ``ForemanStore`` (its own pool of connections, its
  own open transaction and its own fences), and its own ``TaskLeases``. The
  engine's store is used by the main thread only: the selector, the
  resident engine's commands, settling what a place left.
- **The task's lease.** Taken by the main thread, handed to the place
  (``TaskLeases.hand_over``) and handed back when the place ends, so the
  engine (a resident's Stop or steer, a failure's block) settles the task
  under the lease it was run under.
- **The process registry** (``foreman.runner.process``): one list under a
  lock, each process keyed by the task whose ``task_scope`` started it (a
  ``ContextVar``, so per thread). A Stop or a steer ends its task's
  processes only; a shutdown ends all.
- **The runners** (``ClaudeCodeRunner``, ``CodexRunner``) and the built-in
  executor: shared, and hold no state of a run (everything a run has is in
  the generator its ``run`` returns).
- **Commands.** A place never reads the engine's commands: the main thread
  reads them (``place_commands``, set by a resident engine) and posts an
  interrupt in the place's mailbox, which the place's own command poll
  raises in its thread, ending its own task's processes first, exactly as a
  step is cut with one place.
- **A shutdown signal** reaches the main thread only. It is noted
  (``process.note_shutdown``) before the processes are ended, and a step
  whose process ends then raises ``EngineShutdown`` in its place instead of
  being taken for a failure.
- **Worktrees.** Adding a tree and reclaiming trees take the repository's
  lock (``repository_lock``); a tree's setup command runs outside it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from ...history.blocks import blocked_kind
from ...domain.errors import EngineCommandInterrupt, ForemanError
from ...domain.holds import task_hold
from ...domain.models import EVERY_BACKEND, Project, Task
from ...domain.settings import places_in_force
from ...history.logs import get_logger, log_event
from ...runner import process
from ...runner.process import EngineShutdown
from ...store import ForemanStore
from ..errors import DefinitionsUnusableError, LeaseLostError, QuotaPauseError, TaskExecutionError
from ..limits import resolve_project_settings
from ..results import DAY_LIMIT, UNUSABLE_DEFINITIONS, ProjectRunResult
from ..selection import PlaceChoice, queue_holders
from .base import OrchestratorBase

_LOGGER = get_logger("places")


#: How long the processes of a place's task are given to die when it is cut.
PLACE_TERMINATE_GRACE_SECONDS = 2.0

#: How long a pass that stops waits for each place to end.
PLACE_JOIN_SECONDS = 60.0


class _Mailbox:
    """The interrupts the pass posts for the tasks of its places.

    A place's command poll reads its task's: it ends that task's processes
    and raises the interrupt in the place's own thread.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._posted: dict[str, BaseException] = {}

    def post(self, task_id: str, interrupt: BaseException) -> None:
        with self._lock:
            self._posted.setdefault(task_id, interrupt)

    def poll(self, task_id: str) -> None:
        with self._lock:
            interrupt = self._posted.pop(task_id, None)
        if interrupt is None:
            return
        process.terminate_task(task_id, grace_seconds=PLACE_TERMINATE_GRACE_SECONDS)
        raise interrupt


@dataclass(eq=False)
class _Place:
    """One task running in its own thread, with its own orchestrator and store."""

    task: Task
    orchestrator: OrchestratorBase
    thread: threading.Thread | None = None
    outcome: Task | None = None
    error: BaseException | None = None
    done: bool = False
    started_at: float = field(default_factory=time.monotonic)


class PlacesPass(OrchestratorBase):
    """A project pass with several places."""

    #: Set by a resident engine (``attach``): reads the engine's commands for
    #: the tasks running in places, and returns an interrupt for each task a
    #: command stops (a steer of that task; a shutdown, every task's).
    place_commands: Callable[[Sequence[str]], list[EngineCommandInterrupt]] | None = None
    #: Set by a resident engine: settles a Stop or a steer once its place has
    #: ended and handed the task's lease back (``settle_interrupt``).
    settle_place_interrupt: Callable[[EngineCommandInterrupt], None] | None = None
    #: Set by a resident engine: blocks a task whose place failed, and says so
    #: in its log, as a failed pass does with one place.
    isolate_place_failure: Callable[[TaskExecutionError], None] | None = None
    #: Set by a resident engine: the next task a person asked to run next, or
    #: None. It takes the next free place, and waits for one.
    take_run_request: Callable[[], str | None] | None = None
    #: How often the pass reads commands while its places run.
    place_tick_seconds: float = 0.25
    #: How often, at most, it looks for a task to start when no place ended.
    place_fill_seconds: float = 1.0

    def places_for(self, project: Project) -> int:
        """How many of the project's tasks the engine runs at once."""

        return places_in_force(resolve_project_settings(project))

    def open_place(self) -> OrchestratorBase:
        """An orchestrator for one place: this engine's, on a store of its own.

        It shares the definitions, the runners, the built-in executor, the
        clock and the holder (it is the same engine) and nothing that holds
        a connection or a lease. It begins with the engine's definitions of
        this moment and reads the project's again itself, between the steps of
        its own task (FOR-F263): what the engine or another place loads never
        changes them under a step (FOR-F61).
        """

        roles, workflows = self.definitions.snapshot()
        store = ForemanStore(self.store.location)
        try:
            place = type(self)(
                store,
                roles=roles,
                workflows=workflows,
                agent_executor=self.agent_executor,
                agent_runners=self.agent_runners,
                builtin_executor=self.builtin_executor,
                runner_sleep=self.runner_sleep,
                utc_now=self.utc_now,
                holder_id=self.holder_id,
                native_step_heartbeat_seconds=self._native_step_heartbeat_seconds,
                notifier=self._given_notifier,
            )
        except BaseException:
            store.close()
            raise
        place.leases.heartbeat_seconds = self.leases.heartbeat_seconds
        # Handed in only when the engine's own were: otherwise they are the project's.
        place._definitions_given = self._definitions_given
        place._definitions_in_force = self._definitions_in_force
        return place

    def _tasks_at_gate(self, project: Project) -> list[Task]:
        """The active sprint's tasks stopped at a gate for a person's decision: each keeps its place.

        What a person approves at a gate is a commit, and work that lands
        ahead of it changes what would merge. A task that asked a question,
        or is blocked, is not one: it gives its place back and still counts
        in what conflicts (ADR-0053 decision 6). A paused one gives its
        place back (ADR-0043).
        """

        return [
            task
            for task in self._tasks_waiting_for_a_person(project)
            if blocked_kind(task, self.store) == "gate"
        ]

    def _tasks_waiting_for_a_person(self, project: Project) -> list[Task]:
        """The active sprint's tasks at a gate or waiting for an answer, not paused."""

        sprint = self.store.get_active_sprint(project.id)
        if sprint is None:
            return []
        return [
            task
            for task in self.store.list_tasks(sprint_id=sprint.id, status="blocked")
            if blocked_kind(task, self.store) in ("gate", "question")
            and task_hold(task) is None
        ]

    def _queue_held_outcome(self, project: Project) -> tuple[str, str] | None:
        """Why nothing new starts when a block of the project's scope holds the queue; or None."""

        sprint = self.store.get_active_sprint(project.id)
        if sprint is None:
            return None
        holders = queue_holders(self.store.list_tasks(sprint_id=sprint.id, status="blocked"))
        if not holders:
            return None
        keys = ", ".join(task.task_key or task.id for task in holders)
        return (
            "held",
            f"{keys} {'holds' if len(holders) == 1 else 'hold'} the project's queue "
            "(a block of the project's scope): nothing new starts until it ends.",
        )

    def _run_in_places(
        self,
        project: Project,
        *,
        places: int,
        requested: Sequence[str] = (),
    ) -> ProjectRunResult:
        """Run the project's tasks in up to ``places`` threads until none runs and none can start.

        The project is read again each time the places are filled, and
        ``places`` with it: a person's change counts from the next task that
        starts (FOR-F174). A change the pass cannot run with starts nothing,
        lets the running tasks end, and then ends the pass: as held, when it
        is of a role or workflow that cannot be used, else with its error.
        """

        # A pass is started by an engine that goes on: a shutdown noted by
        # an earlier one in this process (a lost lock) is not this pass's.
        process.clear_shutdown_note()
        mailbox = _Mailbox()
        changed = threading.Condition()
        running: dict[str, _Place] = {}
        executed: list[str] = []
        blocked: list[str] = []
        #: The backends found spent in this pass: their steps wait.
        spent: set[str] = set()
        quota: QuotaPauseError | None = None
        #: A shutdown command, raised once every place has ended.
        shutdown: EngineCommandInterrupt | None = None
        #: A shutdown signal one place's step met.
        signalled: BaseException | None = None
        pending = list(requested)
        resource_waits: dict[str, str] = {}
        #: The spent backends the tasks left wait for, for the pass to say.
        waited_backends: set[str] = set()
        engine_available = self.backend_available

        def available(backend: str) -> bool:
            if backend in spent or EVERY_BACKEND in spent:
                return False
            return engine_available(backend) if engine_available is not None else True

        last_fill: float | None = None
        #: The change of the project it cannot run with, once said.
        refused_change: str | None = None
        #: Why the pass ended, once no place runs and none can start.
        final: tuple[str, str] | None = None

        def start(task: Task) -> None:
            place_orchestrator = self.open_place()
            place_orchestrator.backend_available = available
            place_orchestrator.command_poll = mailbox.poll
            self.leases.hand_over(task.id, project.id, place_orchestrator.leases)
            place = _Place(task=task, orchestrator=place_orchestrator)

            def body() -> None:
                try:
                    place.outcome = place_orchestrator._run_task_isolated(project, task)
                except BaseException as exc:  # noqa: BLE001 - settled by the pass
                    place.error = exc
                finally:
                    with changed:
                        place.done = True
                        changed.notify_all()

            place.thread = threading.Thread(
                target=body, name=f"foreman-place-{task.task_key or task.id}", daemon=True
            )
            running[task.id] = place
            log_event(
                _LOGGER,
                "places.task_started",
                project_id=project.id,
                task_id=task.id,
                places=places,
                running=len(running),
            )
            place.thread.start()

        def settle(place: _Place) -> None:
            nonlocal quota, shutdown, signalled
            task_id = place.task.id
            running.pop(task_id, None)
            if place.thread is not None:
                place.thread.join(timeout=PLACE_JOIN_SECONDS)
            # The lease comes back to the engine, which settles the task under it.
            place.orchestrator.leases.hand_over(task_id, project.id, self.leases)
            try:
                place.orchestrator.close()
            finally:
                place.orchestrator.store.close()
            error = place.error
            if error is None:
                executed.append(task_id)
                if place.outcome is not None and place.outcome.status == "blocked":
                    blocked.append(task_id)
                return
            if isinstance(error, EngineCommandInterrupt):
                command = getattr(error.command, "command", None)
                if command == "shutdown":
                    shutdown = shutdown or error
                    self.release_task(task_id)
                elif self.settle_place_interrupt is not None:
                    self.settle_place_interrupt(error)
                else:
                    self.forgive_step_visit(task_id)
                    self.release_task(task_id)
                return
            if isinstance(error, (EngineShutdown, KeyboardInterrupt)):
                signalled = signalled or error
                self.release_task(task_id)
                return
            if isinstance(error, QuotaPauseError):
                spent.add(error.backend or EVERY_BACKEND)
                quota = quota or error
                executed.append(task_id)
                return
            if isinstance(error, LeaseLostError):
                # The task is another engine's now; this one walks away.
                self.leases.forget(task_id)
                log_event(
                    _LOGGER,
                    "places.task_lease_lost",
                    level=logging.WARNING,
                    project_id=project.id,
                    task_id=task_id,
                    reason=str(error),
                )
                return
            failure = (
                error if isinstance(error, TaskExecutionError) else TaskExecutionError(task_id, error)
            )
            blocked.append(task_id)
            if self.isolate_place_failure is not None:
                self.isolate_place_failure(failure)
            else:
                self.block_task_for_error(task_id, str(failure.cause) or repr(failure.cause))
            log_event(
                _LOGGER,
                "places.task_failed",
                level=logging.ERROR,
                project_id=project.id,
                task_id=task_id,
                reason=str(failure.cause),
            )

        def stop_every_place(interrupt_for: Callable[[str], BaseException]) -> None:
            for task_id in list(running):
                mailbox.post(task_id, interrupt_for(task_id))

        try:
            while True:
                ended = [place for place in list(running.values()) if place.done]
                for place in ended:
                    settle(place)
                stopping = shutdown is not None or signalled is not None
                if stopping:
                    stop_every_place(lambda task_id: EngineShutdown("shutdown"))
                if self.place_commands is not None and running and not stopping:
                    for interrupt in self.place_commands(list(running)):
                        if getattr(interrupt.command, "command", None) == "shutdown":
                            shutdown = shutdown or interrupt
                        if interrupt.task_id is not None:
                            mailbox.post(interrupt.task_id, interrupt)
                    stopping = shutdown is not None
                if not stopping:
                    if self.take_run_request is not None:
                        while (asked := self.take_run_request()) is not None:
                            if asked not in pending:
                                pending.append(asked)
                    now = time.monotonic()
                    fill = (
                        ended
                        or not running
                        or last_fill is None
                        or now - last_fill >= self.place_fill_seconds
                    )
                    if fill:
                        last_fill = now
                    # Newer code waits for the places to empty. What a person
                    # asked for by name meanwhile is kept for the next pass.
                    if fill and self.new_code_waits is not None and self.new_code_waits():
                        if not running:
                            final = ("yielded", "")
                            break
                        # A place may be free: say what holds the others (FOR-F352).
                        if self.sprints.runs_tasks(project):
                            self.selector.explain_new_code_wait(
                                project,
                                running_ids=list(running),
                                at_gate=[task.id for task in self._tasks_at_gate(project)],
                            )
                        fill = False
                    if fill:
                        try:
                            project = self._project_now(project)
                            places = self.places_for(project)
                        except ForemanError as exc:
                            if not running:
                                if isinstance(exc, DefinitionsUnusableError):
                                    final = (UNUSABLE_DEFINITIONS, str(exc))
                                    break
                                raise
                            fill = False
                            if str(exc) != refused_change:
                                refused_change = str(exc)
                                log_event(
                                    _LOGGER,
                                    "places.change_refused",
                                    level=logging.WARNING,
                                    project_id=project.id,
                                    reason=refused_change,
                                )
                    if fill and (over := self.day_limit.reached(project)) is not None:
                        # Nothing new starts; the steps under way finish.
                        if not running:
                            final = (DAY_LIMIT, over.sentence())
                            break
                        fill = False
                    if fill:
                        resource_waits.clear()
                        # Tasks start only while the sprint is at a tasks step.
                        choice = PlaceChoice() if not self.sprints.runs_tasks(project) else self.selector.select_for_places(
                            project,
                            places=places,
                            running_ids=list(running),
                            at_gate=[task.id for task in self._tasks_at_gate(project)],
                            requested=pending,
                            waits_for_backend=self._waits_for_backend_in(
                                available, waited_backends
                            ),
                            waits_for_resources=self._waits_for_resources(
                                project, resource_waits
                            ),
                        )
                        for task in choice.start:
                            start(task)
                        pending = [task_id for task_id in pending if task_id not in running]
                if not running:
                    if stopping:
                        break
                    final = self._places_idle_outcome(project)
                    if final is None:
                        # Autonomous mode started the next sprint: fill again.
                        last_fill = None
                        continue
                    break
                with changed:
                    if not any(place.done for place in running.values()):
                        changed.wait(timeout=self.place_tick_seconds)
        except BaseException as exc:
            # A signal or a lost lock in the main thread, or an error of the
            # engine's own: every place's step is cut, settled as killed, and
            # its task stays resumable. None is left running without the
            # thread that settles it.
            if isinstance(exc, (EngineShutdown, KeyboardInterrupt)):
                process.note_shutdown()
            stop_every_place(lambda task_id: EngineShutdown("the engine's pass stopped"))
            for place in list(running.values()):
                if place.thread is not None:
                    place.thread.join(timeout=PLACE_JOIN_SECONDS)
                settle(place)
            raise

        if shutdown is not None:
            # The resident engine settles the command, and stops.
            raise shutdown
        if signalled is not None:
            raise signalled
        if quota is not None:
            return ProjectRunResult(
                project_id=project.id,
                executed_task_ids=tuple(executed),
                blocked_task_ids=tuple(blocked),
                stop_reason="quota_exhausted",
                retry_after=quota.retry_after,
                detail=quota.detail,
                backend=quota.backend,
            )
        stop_reason, detail = final or ("idle", "")
        if waited_backends and stop_reason == "waiting":
            detail = (
                "The steps left need a backend whose usage window is spent "
                f"({', '.join(sorted(waited_backends))}): they run when it resets."
            )
        if resource_waits and stop_reason in {"waiting", "blocked", "waiting_for_decision"}:
            said = "; ".join(f"{key} waits for {why}" for key, why in resource_waits.items())
            detail = f"{detail} {said}.".strip() if detail else f"{said}."
        return ProjectRunResult(
            project_id=project.id,
            executed_task_ids=tuple(executed),
            blocked_task_ids=tuple(blocked),
            stop_reason=stop_reason,
            detail=detail,
        )

    def _places_idle_outcome(self, project: Project) -> tuple[str, str] | None:
        """Why a pass with no place running ends; None when a next sprint started."""

        held = self._queue_held_outcome(project)
        if held is not None:
            return held
        waiting = self._tasks_waiting_for_a_person(project)
        if waiting:
            keys = ", ".join(task.task_key or task.id for task in waiting)
            return (
                "waiting_for_decision",
                f"{keys} {'waits' if len(waiting) == 1 else 'wait'} for a decision.",
            )
        return self._sprint_end_reason(project)
