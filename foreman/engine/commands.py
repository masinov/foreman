"""Running a command for a step: one way in, wherever it runs (ADR-0053 decision 4).

A command step and the test step run a command line and record how it
ended. Where it runs is behind one interface of three calls:

- ``start`` begins the command and returns what stands for it, or raises
  ``CommandNotStarted`` when there is nowhere to begin it,
- ``follow`` yields its output as it comes, a tick while it is silent, and
  at the end how it ended (a ``CommandEnd``, always the last item),
- ``cancel`` ends it and what it started, and nothing else.

``ServerCommands`` runs it on the engine's machine, in the working directory
given. ``WorkerCommands`` sends it to a worker, which runs it in a copy of
the commit the directory is at (ADR-0047 section 4). A job on an outside
manager (ADR-0051 decision 9) fits behind the same three calls: start is the
submission, follow is the polling, cancel is the manager's cancel. That is
not built here.

``run_to_end`` is the only caller the steps need: it starts, follows, calls
the step's interrupt poll on each tick, and cancels when the poll raises (a
person's Stop, an engine command).
"""

from __future__ import annotations

import os
import selectors
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..domain.childenv import AGENT_STEP_ENV
from ..domain.on_a_copy import refuse_on_a_copy
from ..domain.settings import without_database_env
from ..repo.git import GitError, head_sha, merge_bases, run_git
from ..repo.transport import repository_of
from ..runner import command as command_step
from ..runner.base import AgentRunConfig
from ..runner.process import ManagedProcess
from ..runner.worker_steps import WorkerStepRunner
from ..store import ForemanStore

#: How often a running command lets its step look for a Stop.
TICK_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class CommandRequest:
    """One command to run: the line, where, for how long, and where its reports go."""

    command: str
    working_dir: Path
    #: The wall-clock limit; 0 is no limit.
    timeout_seconds: int
    #: Where the JUnit reports the command writes end up on the server
    #: (ADR-0035); None for a command whose reports nobody reads.
    report_dir: Path | None = None
    #: The task's single merge base with the project's default branch, handed
    #: to the command as ``FOREMAN_TASK_BASE``; None for a sprint step or when
    #: there is no single base.
    task_base: str | None = None
    #: What the command's environment has besides the engine's (on the server only).
    env: Mapping[str, str] = field(default_factory=dict)
    #: The command runs code an agent wrote (the project's tests), so it carries the mark
    #: of an agent's step and the command line refuses a person's commands in it (FOR-F253).
    #: A workflow's command step does not: its line is the project's own.
    runs_agent_code: bool = False
    #: What is being run, for the words a wait is said in ("the tests").
    what: str = "the command"


@dataclass(frozen=True, slots=True)
class CommandOutput:
    """A line the command wrote, or one Foreman says about its run (``stream`` is ``foreman``)."""

    stream: str
    text: str


@dataclass(frozen=True, slots=True)
class CommandTick:
    """Nothing new: the moment a step looks for a Stop."""


@dataclass(frozen=True, slots=True)
class CommandEnd:
    """How a command ended, or why it could not be run."""

    #: None when it timed out or could not be run.
    exit_code: int | None = None
    timed_out: bool = False
    duration_seconds: float = 0.0
    stdout: str = ""
    stderr: str = ""
    #: The commit it ran on, where that is known.
    head_sha: str | None = None
    #: ``worker`` when a worker ran it; None on the server.
    on: str | None = None
    worker: str | None = None
    #: Reports the place could not send back, each with why.
    report_problems: tuple[str, ...] = ()
    #: Why the command could not be run to an end; empty when it was.
    problem: str = ""
    #: The place stopped answering while it ran: it can be sent again.
    lost: bool = False

    @property
    def ran(self) -> bool:
        return not self.problem

    @property
    def passed(self) -> bool:
        return self.ran and not self.timed_out and self.exit_code == 0


CommandEvent = CommandOutput | CommandTick | CommandEnd


class CommandNotStarted(Exception):
    """There was nowhere to begin the command; nothing ran and nothing is recorded as run."""


class CommandExecutor(Protocol):
    """A place a command runs: entered through start, follow and cancel."""

    def start(self, request: CommandRequest) -> Any:
        """Begin the command; what is returned stands for it in the other two calls.

        Raises ``CommandNotStarted`` when there is nowhere to begin it.
        """

    def follow(self, handle: Any) -> Iterator[CommandEvent]:
        """Its output and ticks as they come, then one ``CommandEnd``."""

    def cancel(self, handle: Any) -> None:
        """End the command and what it started. Safe to call on one that has ended."""


@dataclass(slots=True)
class _ServerRun:
    request: CommandRequest
    proc: subprocess.Popen[str]
    managed: ManagedProcess
    started_at: float
    #: The command was ended by ``cancel``: nothing of it is left to end.
    cancelled: bool = False


class ServerCommands:
    """Runs a command on the engine's machine, in the working directory given."""

    def __init__(self, *, name: str = "command", tick_seconds: float | None = None) -> None:
        #: The process's name among the engine's children.
        self.name = name
        self._tick_seconds = tick_seconds

    def start(self, request: CommandRequest) -> _ServerRun:
        refuse_on_a_copy()
        env = {**without_database_env(os.environ), **request.env}
        env.pop(command_step.TASK_BASE_ENV, None)
        if request.task_base is not None:
            env[command_step.TASK_BASE_ENV] = request.task_base
        if request.report_dir is not None:
            env[command_step.REPORT_DIR_ENV] = str(request.report_dir)
        if request.runs_agent_code:
            env[AGENT_STEP_ENV] = "1"
        proc = subprocess.Popen(
            ["bash", "-lc", request.command],
            cwd=request.working_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            # A group of its own: a Stop ends the command and what it started,
            # and no other task's processes (ADR-0051 decision 5).
            start_new_session=True,
            env=env,
        )
        # Registered (not pumped) so a shutdown signal kills the whole
        # process group along with any agent processes.
        managed = ManagedProcess(proc, name=self.name, pump=False)
        return _ServerRun(request, proc, managed, time.monotonic())

    def follow(self, handle: _ServerRun) -> Iterator[CommandEvent]:
        proc, request = handle.proc, handle.request
        assert proc.stdout is not None
        assert proc.stderr is not None
        tick = TICK_SECONDS if self._tick_seconds is None else self._tick_seconds
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ, "stdout")
        selector.register(proc.stderr, selectors.EVENT_READ, "stderr")
        chunks: dict[str, list[str]] = {"stdout": [], "stderr": []}
        deadline = (
            handle.started_at + request.timeout_seconds if request.timeout_seconds > 0 else None
        )
        timed_out = False
        last_tick = time.monotonic()
        ended = False
        try:
            while selector.get_map():
                wait = tick
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    wait = min(wait, remaining)
                if time.monotonic() - last_tick >= tick:
                    last_tick = time.monotonic()
                    yield CommandTick()
                for key, _ in selector.select(timeout=wait):
                    stream_name = str(key.data)
                    line = key.fileobj.readline()  # type: ignore[union-attr]
                    if line == "":
                        selector.unregister(key.fileobj)
                        continue
                    chunks[stream_name].append(line)
                    yield CommandOutput(stream_name, line.rstrip("\n"))
            ended = True
        finally:
            selector.close()
            if handle.cancelled:
                pass
            elif timed_out or not ended:
                # Out of time, or the step stopped following: nothing of it stays.
                handle.cancelled = True
                handle.managed.kill()
            else:
                proc.wait()
                handle.managed.close()
        yield CommandEnd(
            exit_code=None if timed_out else proc.returncode,
            timed_out=timed_out,
            duration_seconds=round(max(time.monotonic() - handle.started_at, 0.0), 1),
            stdout="".join(chunks["stdout"]).strip(),
            stderr="".join(chunks["stderr"]).strip(),
            head_sha=head_of(request.working_dir),
        )

    def cancel(self, handle: _ServerRun) -> None:
        if not handle.cancelled:
            handle.cancelled = True
            handle.managed.kill()


@dataclass(slots=True)
class _WorkerRun:
    request: CommandRequest
    repository: dict[str, Any]
    events: Iterator[Any]
    started_at: float
    closed: bool = field(default=False)


class WorkerCommands:
    """Sends a command to a worker, which runs it in a copy of the commit (ADR-0047 section 4).

    The worker's machine has what the command needs and the server's has
    not. It runs the command in a throwaway clone of the commit the server
    holds, so what runs is what is committed, and sends back the output and
    the JUnit reports. A worker that is lost, or a command that could not be
    started, is a command that could not be run: not one that failed.
    """

    def __init__(
        self,
        store: ForemanStore,
        *,
        project_id: str,
        task_id: str | None = None,
        instance_id: str | None = None,
        labels: tuple[str, ...] = (),
        tick_seconds: float | None = None,
    ) -> None:
        if task_id is None and instance_id is None:
            raise ValueError("WorkerCommands requires a task_id or an instance_id.")
        self.store = store
        self.project_id = project_id
        self.task_id = task_id
        self.instance_id = instance_id
        self.labels = tuple(labels)
        self._tick_seconds = tick_seconds

    def start(self, request: CommandRequest) -> _WorkerRun:
        repository = repository_of(request.working_dir, accepts_commits=False)
        if repository is None:
            raise CommandNotStarted(
                "the task has no checkout" if self.task_id is not None else "the step has no checkout"
            )
        runner = WorkerStepRunner(
            self.store,
            project_id=self.project_id,
            task_id=self.task_id,
            instance_id=self.instance_id,
            labels=self.labels,
            repository=repository,
            tick_seconds=TICK_SECONDS if self._tick_seconds is None else self._tick_seconds,
        )
        env = (
            {command_step.TASK_BASE_ENV: request.task_base}
            if request.task_base is not None
            else {}
        )
        if request.runs_agent_code:
            env[AGENT_STEP_ENV] = "1"
        events = runner.run(
            AgentRunConfig(
                backend=command_step.COMMAND_BACKEND,
                model=None,
                prompt=request.command,
                working_dir=request.working_dir,
                session_id=None,
                permission_mode="",
                env=env,
                timeout_seconds=request.timeout_seconds,
            )
        )
        return _WorkerRun(request, dict(repository), events, time.monotonic())

    def follow(self, handle: _WorkerRun) -> Iterator[CommandEvent]:
        request = handle.request
        lines: list[str] = []
        finished: dict[str, Any] | None = None
        problem = ""
        lost = False
        worker: str | None = None
        try:
            for event in handle.events:
                kind, payload = event.event_type, event.payload
                if kind == "agent.tick":
                    yield CommandTick()
                elif kind == command_step.OUTPUT:
                    text = str(payload.get("text", ""))
                    lines.append(text)
                    yield CommandOutput("stdout", text)
                elif kind == command_step.FINISHED:
                    finished = dict(payload)
                elif kind == "agent.worker_acquired":
                    worker = payload.get("worker")
                elif kind == "agent.worker_waiting":
                    pinned = payload.get("worker")
                    who = f"worker {pinned}" if pinned else "a worker"
                    yield CommandOutput(
                        "foreman",
                        f"Waiting for {who} to run {request.what}"
                        + (f" (labels: {', '.join(self.labels)})" if self.labels else "")
                        + ".",
                    )
                elif kind == "agent.error":
                    if payload.get("events_refused"):
                        # No result is taken from a stream the server refused.
                        finished = None
                    if not lost:
                        # The problem that lost the worker is the one to say.
                        problem = str(payload.get("error") or "The worker reported an error.")
                        lost = bool(payload.get("lease_expired"))
        except Exception as exc:  # noqa: BLE001 - what the worker reported, as the step's own failure
            if not lost:
                problem = str(exc) or type(exc).__name__
        finally:
            # Also when the step stopped following: the worker is told and ends the command.
            self.cancel(handle)

        output = "\n".join(lines).strip()
        head = handle.repository.get("head")
        if finished is None:
            yield CommandEnd(
                duration_seconds=round(max(time.monotonic() - handle.started_at, 0.0), 1),
                stdout=output,
                head_sha=str(head) if head else None,
                on="worker",
                worker=worker,
                problem=problem or "the step ended without a result.",
                lost=lost,
            )
            return
        if request.report_dir is not None:
            command_step.restore_reports(dict(finished.get("reports") or {}), request.report_dir)
        timed_out = bool(finished.get("timed_out"))
        yield CommandEnd(
            exit_code=None if timed_out else finished.get("exit_code"),
            timed_out=timed_out,
            duration_seconds=float(finished.get("duration_seconds") or 0.0),
            stdout=output,
            head_sha=str(head) if head else None,
            on="worker",
            worker=worker,
            report_problems=tuple(map(str, finished.get("report_problems") or ())),
        )

    def cancel(self, handle: _WorkerRun) -> None:
        if not handle.closed:
            handle.closed = True
            handle.events.close()  # type: ignore[attr-defined]


def head_of(working_dir: Path) -> str | None:
    """The commit ``working_dir`` is at, or None when it is not a checkout."""

    try:
        return head_sha(working_dir) or None
    except OSError:
        return None


def task_base_of(working_dir: Path, default_branch: str | None) -> str | None:
    """The single merge base of ``working_dir``'s HEAD and ``default_branch``, or None.

    None when ``default_branch`` is empty or cannot be read, when the two
    share no history, when they have several merge bases (a criss-cross), or
    when ``working_dir`` is not a checkout.
    """

    branch = (default_branch or "").strip()
    if not branch:
        return None
    try:
        bases = merge_bases(working_dir, f"refs/heads/{branch}", "HEAD")
    except (GitError, OSError):
        return None
    return bases[0] if len(bases) == 1 else None


def is_the_commit(working_dir: Path, *, untracked: bool = True) -> bool:
    """Whether the checkout at ``working_dir`` holds its commit and no change beside it.

    Files git ignores do not count; with ``untracked`` false, nor do files
    git does not track (what a command leaves behind, as against what it
    changed). False when git cannot say: what cannot be shown to be the
    commit is not taken for it.
    """

    try:
        status = run_git(
            working_dir, "status", "--porcelain", f"--untracked-files={'normal' if untracked else 'no'}"
        )
    except (GitError, OSError):
        return False
    return status.stdout == ""


def run_to_end(
    executor: CommandExecutor,
    request: CommandRequest,
    *,
    on_output: Callable[[CommandOutput], None],
    on_started: Callable[[], None] | None = None,
    interrupt_poll: Callable[[], None] | None = None,
) -> CommandEnd:
    """Start ``request``, follow it to its end, and say how it ended.

    ``on_started`` is called once the command has begun, before any of its
    output. ``interrupt_poll`` is called on each tick; when it raises (a
    person's Stop), the command is cancelled and the exception goes on up.
    ``CommandNotStarted`` goes on up too: nothing began.
    """

    handle = executor.start(request)
    events: Iterator[CommandEvent] | None = None
    end: CommandEnd | None = None
    try:
        # Inside the guard: a start that cannot be recorded ends the command too.
        if on_started is not None:
            on_started()
        events = executor.follow(handle)
        for event in events:
            if isinstance(event, CommandTick):
                if interrupt_poll is not None:
                    interrupt_poll()
            elif isinstance(event, CommandOutput):
                on_output(event)
            else:
                end = event
    except BaseException:
        executor.cancel(handle)
        raise
    finally:
        close = getattr(events, "close", None)
        if close is not None:
            close()
    if end is None:
        return CommandEnd(problem="the command ended without a result.")
    return end
