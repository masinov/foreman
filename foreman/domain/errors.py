"""Shared exception types for Foreman."""

from __future__ import annotations


class ForemanError(Exception):
    """Base exception for Foreman runtime failures."""


class FencedWriteError(ForemanError):
    """A write made under a task lease that a newer lease has replaced.

    Every lease on a task carries a fencing number, one higher than the
    lease before it. A holder writes the task only while no lease with a
    higher number exists: once another engine has taken the task over, the
    old holder's writes are refused, however late they arrive.
    """


class DatabaseCopyError(ForemanError):
    """What was asked for is not done on a copy of the database.

    A copy (``foreman/store/review_copy.py``) keeps each project's real
    repository path and settings: an engine on it would run agents in the real
    worktrees and could merge into the real default branch, and a request or a
    command would change the real repository (``domain/on_a_copy.py``).
    """

    #: Its ``code`` in the API's error envelope: a worker told this stops, where
    #: after another refusal it asks again.
    code = "database_copy"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "No engine or worker runs on a copy of the database: its projects name "
            "the real repositories."
        )


class EngineCommandInterrupt(BaseException):
    """Raised inside the orchestrator to stop the running step for a command.

    A ``BaseException`` for the same reason as
    :class:`~foreman.runner.process.EngineShutdown`: the orchestrator's
    defensive ``except Exception`` fallbacks turn an exception into a failed
    agent outcome, and a user's Stop or a `steer_task` is not an agent
    failure. It propagates through the same guarded-step path a shutdown takes
    — the run is settled as ``killed`` and the task keeps its resume point —
    and the resident engine settles the command once the stack has unwound.

    It lives here rather than in ``foreman.engine.resident.base`` because the orchestrator
    must catch it and ``foreman.engine.resident.base`` imports the orchestrator.
    """

    def __init__(self, command: object, *, task_id: str | None = None) -> None:
        name = getattr(command, "command", command)
        super().__init__(f"Engine command {name!r} stopped the running step.")
        self.command = command
        self.task_id = task_id


class TaskStoppedInterrupt(EngineCommandInterrupt):
    """Raised inside the orchestrator when a user stopped the running task.

    A Stop is a pause with mode ``now`` on the task (ADR-0043), read from the
    task itself rather than from a command, so it outlives any engine. It
    unwinds exactly as a command interrupt does: the run is settled as
    ``killed`` and the task keeps its resume point. ``command`` is None.
    """

    def __init__(self, task_id: str, *, requested_by: str | None = None) -> None:
        BaseException.__init__(
            self,
            f"Stopped by {requested_by}." if requested_by else "Stopped by a user.",
        )
        self.command = None
        self.task_id = task_id
        self.requested_by = requested_by
