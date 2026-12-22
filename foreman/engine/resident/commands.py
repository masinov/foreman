"""The engine command table: reading, applying and finishing commands (ADR-0011).

What is left in the table is what is a message to a worker: ``run_task``,
``steer_task``, ``retry`` and ``shutdown``. ``pause``, ``resume`` and ``stop_task``
were retired by ADR-0043: a user's holds are rows on the work, read by
every worker, and a command naming one is rejected with where it went.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from ...domain.errors import EngineCommandInterrupt, TaskStoppedInterrupt
from ...domain.models import (
    ENGINE_COMMANDS_NEEDING_A_RESIDENT_ENGINE,
    EngineCommand,
)
from ...runner import process
from ..holds import hold_of
from ..selection import describe_unmet_dependencies
from .base import ResidentEngineBase, _runnable_on_request

#: Recorded on commands a starting engine refuses because they were addressed
#: to a resident engine that is no longer there.
STALE_COMMAND_DETAIL = "no engine was resident"


#: Why a command an earlier engine had picked up, but not finished, is closed.
UNFINISHED_COMMAND_DETAIL = "the engine stopped before it finished applying this command"


#: How long a terminated agent process group is given to die before the engine
#: stops waiting for it.
COMMAND_TERMINATE_GRACE_SECONDS = 2.0


#: The commands ADR-0043 retired, and what replaced each.
RETIRED_COMMANDS: dict[str, str] = {
    "pause": "a pause is now on the work: `foreman pause`, or Pause in the dashboard",
    "resume": "a pause is lifted on the work: `foreman resume`, or Resume in the dashboard",
    "stop_task": "a Stop is now a pause that cuts the step: `foreman pause --now`, or Stop",
}


def retired_detail(name: str) -> str:
    return f"`{name}` is no longer an engine command (ADR-0043); {RETIRED_COMMANDS[name]}."


class CommandHandling(ResidentEngineBase):
    """Applying engine commands."""

    def _reject_stale_commands(self, *, pending: bool = True) -> None:
        """Settle commands left over from an engine that is gone.

        A pending `shutdown` or `steer_task` describes an intent about a
        process that is no longer running: applying it to *this* engine would
        stop a service nobody asked to stop. A `run_task` describes work
        rather than a process, and work outlives the engine, so it is left
        pending for the first pass to pick up. A retired command (`pause`,
        `resume`, `stop_task`) is rejected with where it went (ADR-0043).

        A command the previous engine had acknowledged but not finished (it
        stopped in between) gets the same treatment: a `run_task` is queued
        again, anything else is closed with the reason.

        ``pending`` is False for an engine that started itself again on newer
        code: a `shutdown` sent in that moment was sent to it, and is applied.
        """

        left = (
            self.store.list_engine_commands(self.project_id, status="pending", limit=1000)
            if pending
            else []
        )
        for command in left:
            if command.command in RETIRED_COMMANDS:
                self._finish_command(command, "rejected", retired_detail(command.command))
                continue
            if command.command not in ENGINE_COMMANDS_NEEDING_A_RESIDENT_ENGINE:
                continue
            self._finish_command(command, "rejected", STALE_COMMAND_DETAIL)
        unfinished = self.store.list_engine_commands(
            self.project_id, status="acknowledged", limit=1000
        )
        for command in reversed(unfinished):  # oldest first
            if command.command in {"run_task", "resume"}:
                self._apply_idle_command(command)
            else:
                self._finish_command(command, "rejected", UNFINISHED_COMMAND_DETAIL)

    def _drain_commands(self) -> None:
        """Apply every pending command, oldest first, before the next pass."""

        while True:
            command = self.store.next_pending_engine_command(self.project_id)
            if command is None:
                return
            self._acknowledge(command)
            self._apply_idle_command(command)

    def _poll_commands(self, running_task_id: str) -> None:
        """Command hook the orchestrator calls before a step and on every tick.

        Returns normally to let the step continue. Raises
        :class:`~foreman.domain.errors.EngineCommandInterrupt` when the command needs
        the running step stopped; the orchestrator settles the run as
        ``killed`` on the way out and :meth:`_settle_interrupt` finishes the
        command once the stack has unwound.
        """

        self._complete_started_run_request(running_task_id)
        while True:
            command = self.store.next_pending_engine_command(self.project_id)
            if command is None:
                return
            self._acknowledge(command)

            if command.command == "shutdown" or (
                command.command == "steer_task" and command.task_id == running_task_id
            ):
                # Kill the agent's whole process group first: the run must be
                # settled against a child that is already gone, not one still
                # writing to the repository. A shutdown ends every task's
                # processes; a steer ends only its own task's.
                if command.command == "shutdown":
                    process.terminate_all(grace_seconds=COMMAND_TERMINATE_GRACE_SECONDS)
                else:
                    process.terminate_task(
                        running_task_id, grace_seconds=COMMAND_TERMINATE_GRACE_SECONDS
                    )
                self._log(
                    "serve.command_interrupting",
                    command_id=command.id,
                    command=command.command,
                    task_id=running_task_id,
                    requested_by=command.requested_by,
                )
                raise EngineCommandInterrupt(command, task_id=running_task_id)

            self._apply_idle_command(command, running_task_id=running_task_id)

    def _poll_commands_of_places(
        self, running_task_ids: Sequence[str]
    ) -> list[EngineCommandInterrupt]:
        """Read the commands while tasks run in places (ADR-0051); the interrupts to post.

        The pass with several places calls this from the engine's thread
        while its places run. A `steer_task` of a running task returns an
        interrupt for that task; a `shutdown` returns one for every running
        task, and is read last. Each place ends its own task's processes when
        its step reads the interrupt. Every other command is applied as
        between passes.
        """

        for task_id in running_task_ids:
            self._complete_started_run_request(task_id)
        interrupts: list[EngineCommandInterrupt] = []
        while True:
            command = self.store.next_pending_engine_command(self.project_id)
            if command is None:
                return interrupts
            self._acknowledge(command)
            stops = (
                list(running_task_ids)
                if command.command == "shutdown"
                else [command.task_id]
                if command.command == "steer_task" and command.task_id in running_task_ids
                else []
            )
            if not stops:
                self._apply_idle_command(command)
                continue
            for task_id in stops:
                self._log(
                    "serve.command_interrupting",
                    command_id=command.id,
                    command=command.command,
                    task_id=task_id,
                    requested_by=command.requested_by,
                )
                interrupts.append(EngineCommandInterrupt(command, task_id=task_id))
            if command.command == "shutdown":
                return interrupts

    def _take_place_run_request(self) -> str | None:
        """The next task a person asked to run, for a pass with places; None when none.

        It takes the next free place, and waits for one (ADR-0051). The
        command is closed when its task starts (``_complete_started_run_request``)
        or, not started, when the pass ends.
        """

        while self._run_requests:
            request = self._take_run_request()
            assert request is not None
            target = self.store.get_task(request[0])
            if target is None or not _runnable_on_request(target):
                self._finish_command(
                    request[1],
                    "completed",
                    f"Task {request[0]!r} was not run on request: it is "
                    f"{target.status if target else 'gone'!r} now.",
                )
                continue
            if hold_of(self.store, target) is not None:
                self._finish_command(
                    request[1],
                    "rejected",
                    f"Task {request[0]!r} was not run on request: it is held "
                    "(paused or blocked) now.",
                )
                continue
            self._place_requests[request[0]] = request
            return request[0]
        return None

    def _finish_place_requests(self, detail: str) -> None:
        """Close the requests a pass with places took and did not start."""

        for task_id, request in list(self._place_requests.items()):
            del self._place_requests[task_id]
            self._finish_command(
                request[1], "completed", f"Task {task_id!r} was not run; {detail}"
            )

    def _apply_idle_command(
        self,
        command: EngineCommand,
        *,
        running_task_id: str | None = None,
    ) -> None:
        """Apply one command that does not need the running step stopped."""

        name = command.command
        if name in RETIRED_COMMANDS:
            self._finish_command(command, "rejected", retired_detail(name))
        elif name == "shutdown":
            self._stopping = True
            self._finish_command(
                command, "completed", "Engine shutting down; no task was running."
            )
        elif name == "run_task":
            self._apply_run_task(command)
        elif name == "retry":
            self._apply_retry(command)
        elif name == "steer_task":
            # Nothing to interrupt. The guidance is recorded and the task's
            # next agent step reads it, as it would have without the command.
            self._finish_command(
                command,
                "completed",
                f"Task {command.task_id!r} was not running a step, so nothing was "
                "interrupted; its next agent step reads the guidance.",
            )
        else:  # pragma: no cover - the schema CHECK constraint prevents this
            self._finish_command(
                command, "rejected", f"Unknown engine command {name!r}."
            )

    def _apply_retry(self, command: EngineCommand) -> None:
        """Lift a wait for a usage window, every backend's or the one named.

        A person says the backend serves again (ADR-0051).
        """

        lifted = self._lift_backend_waits(
            "serve.quota_wait_lifted",
            backend=command.backend,
            requested_by=command.requested_by,
        )
        if lifted:
            detail = (
                f"The wait for the usage window of {', '.join(lifted)} was lifted: "
                "the next pass runs its steps again."
            )
        elif command.backend is not None:
            detail = (
                f"The engine was not waiting for the usage window of {command.backend}; "
                "nothing to retry."
            )
        else:
            detail = "The engine was not waiting for a backend's usage window; nothing to retry."
        self._finish_command(command, "completed", detail)

    def _apply_run_task(self, command: EngineCommand) -> None:
        """Queue a `run_task` for the next pass, or reject it with a reason.

        A queued request stays ``acknowledged``; it is ``completed`` when the
        pass that ran the task has ended, with what happened as its detail.
        """

        if not self._accepts_run_requests:
            self._finish_command(
                command,
                "rejected",
                "A one-shot `foreman run` holds this project and ends after its "
                "pass, so it cannot take a run request. Ask again when it has "
                "finished, or start `foreman serve`.",
            )
            return
        task_id = command.task_id
        if not task_id:
            self._finish_command(
                command, "rejected", "run_task needs a task id."
            )
            return
        task = self.store.get_task(task_id)
        if task is None:
            self._finish_command(
                command, "rejected", f"Unknown task {task_id!r}."
            )
            return
        if task.project_id != self.project_id:
            self._finish_command(
                command,
                "rejected",
                f"Task {task_id!r} belongs to project {task.project_id!r}, "
                f"not {self.project_id!r}.",
            )
            return
        if not _runnable_on_request(task):
            self._finish_command(
                command,
                "rejected",
                f"Task {task_id!r} is {task.status!r} and not runnable. Only a "
                "todo task, or an in_progress task with a persisted resume "
                "point, can be run on request.",
            )
            return
        if hold_of(self.store, task) is not None:
            # A request to run a task does not pass a user's hold (ADR-0043).
            self._finish_command(
                command,
                "rejected",
                f"Task {task_id!r} is held (paused or blocked); resume or unblock "
                "it first.",
            )
            return
        waits = describe_unmet_dependencies(self.store, task) if task.status == "todo" else None
        if waits is not None:
            # Run next changes the order, never what a task waits for (FOR-224).
            self._finish_command(
                command,
                "rejected",
                f"{waits}; it can run once they are done.",
            )
            return
        self._run_requests.append((task_id, command))
        position = len(self._run_requests)
        self.store.mark_engine_command(
            command.id,
            "acknowledged",
            detail=(
                f"Task {task_id!r} will run next."
                if position == 1
                else f"Task {task_id!r} is queued to run ({position} requests ahead of the sprint)."
            ),
        )

    def _settle_interrupt(self, interrupt: EngineCommandInterrupt) -> None:
        """Finish the command whose interrupt just unwound the stack.

        By now the orchestrator has settled the run as ``killed`` and the task
        is resumable at its persisted step. A user's Stop leaves it paused
        there; a `steer_task` starts the step again; a `shutdown` ends the
        engine.
        """

        if isinstance(interrupt, TaskStoppedInterrupt):
            self._settle_stop(interrupt)
            return
        command = interrupt.command
        assert isinstance(command, EngineCommand)  # only this module raises it
        task_id = interrupt.task_id

        if command.command == "steer_task":
            # The task stays exactly where it was, in progress at the step
            # that was interrupted, and the engine keeps going: its next pass
            # starts that step again, with the guidance in the prompt and, for
            # a role that keeps its session, in the conversation it had. The
            # interrupted visit did not finish, so it is not counted against
            # the step's limit.
            if task_id:
                self.orchestrator.forgive_step_visit(task_id)
                self.orchestrator.release_task(task_id)
            detail = (
                f"Interrupted task {task_id!r} to read guidance: the agent process "
                "group was terminated, its run settled as killed, and the step "
                "starts again."
            )
        else:
            # `shutdown` leaves the task resumable. The lease goes back so the
            # task is not pinned to an engine that has stopped working on it;
            # the guarded step usually released it already, and releasing
            # twice is a no-op.
            if task_id:
                self.orchestrator.release_task(task_id)
            self._stopping = True
            detail = (
                f"Shut down during task {task_id!r}: the agent process group was "
                "terminated, its run settled as killed, and the task is resumable."
                if task_id
                else "Shut down during a sprint step: the running step was stopped, "
                "its run settled as killed, and the sprint keeps its step."
            )
        self._finish_command(command, "completed", detail, task_id=task_id)

    def _settle_stop(self, interrupt: TaskStoppedInterrupt) -> None:
        """Finish a user's Stop once the cut step's run is settled.

        The task stays paused at the step that was cut, resumable; Resume
        runs that step again from its start. The cut visit is not counted
        against the step's limit: a user cut it, it did not fail.
        """

        task_id = interrupt.task_id
        if not task_id:
            return
        self.orchestrator.forgive_step_visit(task_id)
        self.orchestrator.release_task(task_id)
        detail = (
            f"Stopped task {task_id!r}: the running step was cut, its run settled "
            "as killed, and the task waits, paused, to run that step again."
        )
        self._log(
            "serve.task_stopped",
            task_id=task_id,
            requested_by=interrupt.requested_by,
        )
        try:
            self.orchestrator.record_engine_event(
                project_id=self.project_id,
                event_type="engine.task_stopped",
                task_id=task_id,
                detail=detail,
                payload={"task_id": task_id, "requested_by": interrupt.requested_by},
            )
        except Exception as exc:  # noqa: BLE001 - a lost trace must not stop the engine
            self._log(
                "serve.command_event_failed",
                level=logging.ERROR,
                reason=str(exc),
            )

    def _acknowledge(self, command: EngineCommand) -> None:
        """Record that this engine has picked a command up."""

        self.store.mark_engine_command(command.id, "acknowledged")
        self._log(
            "serve.command_acknowledged",
            command_id=command.id,
            command=command.command,
            task_id=command.task_id,
            requested_by=command.requested_by,
        )

    def _finish_command(
        self,
        command: EngineCommand,
        status: str,
        detail: str,
        *,
        task_id: str | None = None,
    ) -> None:
        """Close a command out and leave a durable trace of what happened."""

        self.store.mark_engine_command(command.id, status, detail=detail)
        event_type = (
            "engine.command_applied" if status == "completed" else "engine.command_rejected"
        )
        self._log(
            f"serve.command_{status}",
            level=logging.INFO if status == "completed" else logging.WARNING,
            command_id=command.id,
            command=command.command,
            task_id=command.task_id or task_id,
            requested_by=command.requested_by,
            detail=detail,
        )
        try:
            self.orchestrator.record_engine_event(
                project_id=self.project_id,
                event_type=event_type,
                task_id=command.task_id or task_id,
                detail=detail,
                payload={
                    "command_id": command.id,
                    "command": command.command,
                    "requested_by": command.requested_by,
                    "task_id": command.task_id,
                    "detail": detail,
                },
            )
        except Exception as exc:  # noqa: BLE001 - a lost trace must not stop the engine
            self._log(
                "serve.command_event_failed",
                level=logging.ERROR,
                command_id=command.id,
                reason=str(exc),
            )

    def _take_run_request(self) -> tuple[str, EngineCommand] | None:
        """Consume the next queued `run_task` request, if one is waiting."""

        if not self._run_requests:
            return None
        return self._run_requests.pop(0)

    def _complete_started_run_request(self, running_task_id: str) -> None:
        """Close the `run_task` command as soon as the engine is on its task.

        The request is pending only until the engine starts the task; a pass
        can run for hours, and a command left ``acknowledged`` for all of it
        would tell the page the request is still waiting.
        """

        placed = self._place_requests.pop(running_task_id, None)
        if placed is not None:
            self._finish_command(placed[1], "completed", f"Task {running_task_id!r} was started.")
        request = self._active_run_request
        if request is None or request[0] != running_task_id:
            return
        self._active_run_request = None
        self._started_run_requests.add(request[1].id)
        self._finish_command(
            request[1], "completed", f"Task {running_task_id!r} was started."
        )

    def _finish_run_request(
        self,
        request: tuple[str, EngineCommand] | None,
        status: str,
        detail: str,
    ) -> None:
        """Close a `run_task` command once its pass has ended.

        A request already closed when its task started is left as it is.
        """

        if request is None:
            return
        if self._active_run_request is request:
            self._active_run_request = None
        if request[1].id in self._started_run_requests:
            self._started_run_requests.discard(request[1].id)
            return
        self._finish_command(request[1], status, detail)

    def _has_pending_command(self) -> bool:
        """True when a command is waiting for this engine to pick it up."""

        return self.store.next_pending_engine_command(self.project_id) is not None
