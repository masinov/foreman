"""Reading and steering the resident engine, from any surface.

Three consumers ask the same questions about a project's engine — the CLI
(``foreman engine status``), the dashboard API, and, later, the intake API:

* is an engine resident on this project, whose is it, and how fresh is its
  heartbeat,
* what is it working on, and what has it been told to do lately,
* and which backends' usage windows it waits for (ADR-0051).

Whether the work may go on is not the engine's state: it is a user's holds
on the work (ADR-0043, ``foreman.domain.holds``).

Who blocked a blocked task (a human gate, or the engine) is answered by
``foreman.definitions.layers.gate_steps``.

Answering those in each surface separately is how two surfaces come to disagree
about the same database. They live here instead, as pure read-side derivations
over :class:`~foreman.store.ForemanStore`, plus the one write-side helper that
is not a plain store call: spawning a local ``foreman serve`` when nothing is
resident yet.

Nothing here holds a process handle. Control of a resident engine goes through
the ``engine_commands`` table (see ADR-0002 and MANUAL §23); the local spawn
below is only the bootstrap for the single-machine case, where there is no
engine yet to send a command to.
"""

from __future__ import annotations

import getpass
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from ..definitions.backends import next_step, next_step_backend
from ..definitions.layers import project_definitions
from ..definitions.roles import RoleLoadError
from ..definitions.task_workflow import task_workflow
from ..definitions.workflows import WorkflowLoadError
from ..repo.context import context_directory
from ..domain.models import (
    EVERY_BACKEND,
    BackendWait,
    EngineCommand,
    EngineLockView,
    Project,
    Task,
)
from ..domain.settings import DATABASE_URL_ENV
from ..store import ForemanStore, database_handoff

__all__ = [
    "EngineStateView",
    "WaitingStep",
    "SERVE_LOG_NAME",
    "ServeSpawn",
    "ServeSpawner",
    "default_command_requester",
    "describe_engine",
    "running_task",
    "serve_command",
    "serve_environment",
    "serve_log_path",
    "spawn_serve",
    "steps_waiting",
]

#: Filename of the detached ``foreman serve`` log inside the context directory.
SERVE_LOG_NAME = "serve.log"

# ── Engine state ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class WaitingStep:
    """A task whose next step needs a backend whose usage window is spent."""

    task: Task
    step: str
    backend: str
    #: The wait it is held by: ``backend``'s, or the one for every backend.
    wait: BackendWait


@dataclass(frozen=True, slots=True)
class EngineStateView:
    """What is known about one project's engine right now.

    ``resident`` means a live lease is held.
    """

    project_id: str
    resident: bool
    lock: EngineLockView | None = None
    lease_expired: bool = False
    heartbeat_age_seconds: float | None = None
    current_task: Task | None = None
    commands: tuple[EngineCommand, ...] = field(default_factory=tuple)
    #: The backends whose spent usage window the resident engine waits for.
    backend_waits: tuple[BackendWait, ...] = field(default_factory=tuple)
    #: The steps those waits hold: the active sprint's tasks whose next step
    #: needs a backend waited for.
    waiting_steps: tuple[WaitingStep, ...] = field(default_factory=tuple)

    @property
    def holder_id(self) -> str | None:
        """Identifier of the engine holding the lock, if any."""

        return self.lock.holder_id if self.lock is not None else None

    @property
    def state(self) -> str:
        """One word for the header: ``resident`` or ``stopped``."""

        return "resident" if self.resident else "stopped"


def running_task(store: ForemanStore, project_id: str) -> Task | None:
    """Return the task whose run is currently in flight, if any.

    A ``running`` run is a stronger signal than an ``in_progress`` task: a task
    keeps that status across an engine restart, while a run is only ``running``
    while an agent step is actually executing.
    """

    runs = store.list_runs(project_id=project_id, status="running")
    for run in reversed(runs):
        # A run of a sprint's workflow instance has no task (FOR-278).
        task = store.get_task(run.task_id) if run.task_id else None
        if task is not None:
            return task
    return None


def describe_engine(
    store: ForemanStore,
    project_id: str,
    *,
    command_limit: int = 0,
    now: datetime | None = None,
) -> EngineStateView:
    """Assemble the engine view for one project.

    ``command_limit`` of zero skips the command listing, for callers (the
    project cards) that only need residency.
    """

    moment = now or datetime.now(timezone.utc)
    lock = store.get_engine_lock(project_id)
    commands: tuple[EngineCommand, ...] = ()
    if command_limit > 0:
        commands = tuple(store.list_engine_commands(project_id, limit=command_limit))
    # Only the resident engine's: what an engine that stopped left is not a
    # wait anyone keeps.
    waits = (
        tuple(store.list_backend_waits(project_id, holder_id=lock.holder_id))
        if lock is not None
        else ()
    )
    return EngineStateView(
        project_id=project_id,
        resident=lock is not None,
        lock=lock,
        lease_expired=lock.is_expired(moment) if lock is not None else False,
        heartbeat_age_seconds=(
            lock.heartbeat_age_seconds(moment) if lock is not None else None
        ),
        current_task=running_task(store, project_id),
        commands=commands,
        backend_waits=waits,
        waiting_steps=steps_waiting(store, project_id, waits),
    )


def steps_waiting(
    store: ForemanStore, project_id: str, waits: Sequence[BackendWait]
) -> tuple[WaitingStep, ...]:
    """The steps the waits hold: which tasks of the active sprint wait, at which step.

    A task waits when it is not finished, not blocked and not paused (a
    pause holds it whatever the window), and the step it runs next is an
    agent's of a backend waited for (a wait for every backend holds every
    agent step). Built-in steps, and other backends' steps, run. Nothing is
    read when there is no wait. Definitions that do not load name no step:
    the engine cannot run the task either, and says why on the task.
    """

    if not waits:
        return ()
    project = store.get_project(project_id)
    sprint = store.get_active_sprint(project_id)
    if project is None or sprint is None:
        return ()
    by_backend = {wait.backend: wait for wait in waits}
    try:
        definitions = project_definitions(store, project_id)
    except (RoleLoadError, WorkflowLoadError):
        return ()
    found: list[WaitingStep] = []
    for task in store.list_tasks(sprint_id=sprint.id, statuses=("todo", "in_progress")):
        if task.paused_at:
            continue
        try:
            workflow = task_workflow(
                store,
                task,
                roles=definitions.roles,
                workflows=definitions.workflows,
                project=project,
            )
        except (RoleLoadError, WorkflowLoadError):
            continue
        if workflow is None:
            continue
        backend = next_step_backend(workflow, definitions.roles, task)
        if backend is None:
            continue
        wait = by_backend.get(backend) or by_backend.get(EVERY_BACKEND)
        if wait is None:
            continue
        found.append(
            WaitingStep(task=task, step=next_step(workflow, task), backend=backend, wait=wait)
        )
    return tuple(found)


def default_command_requester() -> str:
    """Name to record on a command when the caller did not name themselves.

    Commands are an audit trail — "who stopped this task" is the first question
    anyone asks — so the requester is never left blank. The OS user name is the
    best answer available from a terminal; a container without a resolvable
    user falls back to a literal rather than failing the command.
    """

    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - no passwd entry, no USER, no LOGNAME
        return "unknown"


# ── Local serve bootstrap ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ServeSpawn:
    """The result of starting a local ``foreman serve``."""

    pid: int
    command: tuple[str, ...]
    log_path: str


#: A spawner takes the argv of a ``foreman serve``, the log file it should
#: write to and, when the process needs more than it inherits, its environment
#: (``env=``); it returns the started process. Injected so callers (and tests)
#: can substitute a recorder for a real fork.
ServeSpawner = Callable[..., ServeSpawn]


def serve_log_path(project: Project) -> Path:
    """Where a locally spawned engine writes its stdout and stderr.

    Inside the project's context directory: it is already the runtime,
    gitignored, per-project scratch space, and an operator looking for "what
    did the engine say" looks there first.
    """

    return context_directory(project) / SERVE_LOG_NAME


def serve_command(project_id: str, db_path: str) -> tuple[str, ...]:
    """Argv for a resident engine on one project, using this interpreter's CLI.

    A Postgres address is not in it: an argument shows in ``ps`` to every user
    of the machine, and the address holds the server's password. It goes in the
    process's environment (:func:`serve_environment`), which ``foreman serve``
    reads when it is given no ``--db``.
    """

    foreman_bin = str(Path(sys.executable).parent / "foreman")
    argument, _ = database_handoff(db_path, DATABASE_URL_ENV)
    if argument is None:
        return (foreman_bin, "serve", project_id)
    return (foreman_bin, "serve", project_id, "--db", argument)


def serve_environment(db_path: str) -> dict[str, str] | None:
    """The environment a spawned engine needs beyond its parent's, or ``None``."""

    _, environment = database_handoff(db_path, DATABASE_URL_ENV)
    return environment or None


def spawn_serve(
    command: Sequence[str], log_path: Path, *, env: dict[str, str] | None = None
) -> ServeSpawn:
    """Start a detached ``foreman serve``, appending its output to ``log_path``.

    Detached deliberately: the engine outlives the dashboard request that
    started it, and — with its own session — outlives the dashboard process
    too. Nothing keeps the handle, because nothing is allowed to steer the
    engine by killing it; a ``shutdown`` command ends it, and a user's holds
    stop the work (ADR-0043).
    """

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log_file:
        process = subprocess.Popen(  # noqa: S603 - argv is built, not shell
            list(command),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env={**os.environ, **env} if env else None,
        )
    return ServeSpawn(pid=process.pid, command=tuple(command), log_path=str(log_path))
