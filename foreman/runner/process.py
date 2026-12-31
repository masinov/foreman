"""Managed child processes for native runners and built-ins.

Every agent or test process Foreman launches goes through ``ManagedProcess``:

- stdout is read on a thread into a queue, so the caller can enforce
  wall-clock time, cost, and lease heartbeats even while the child is silent;
- stderr is drained continuously into a bounded buffer, so a chatty child can
  never deadlock on a full pipe;
- the child runs in its own session, so ``terminate`` and ``kill`` reach the
  whole process group (test runners, dev servers, subagents the child spawned);
  on Windows, which has no process group to signal, the child is put in a job
  object that does the same (``process_windows``);
- live processes sit in a registry that ``install_shutdown_handlers`` drains
  on SIGTERM, SIGINT, and interpreter exit;
- each registered process is keyed by the task it was started for (the
  ``task_scope`` it was started in, or an explicit ``task_id``), so a user's
  Stop or a steer ends only that task's groups (``terminate_task``), while a
  shutdown or a lost lock still ends all of them (``terminate_all``).

The wrapper degrades gracefully around fake processes used in tests: streams
may only support ``readline``, iteration, or ``read``, and a process without a
``pid`` is signalled through its own ``terminate`` / ``kill`` methods.
"""

from __future__ import annotations

import atexit
import contextvars
import os
import queue
import signal
import sys
import subprocess
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..domain.on_a_copy import refuse_on_a_copy
from . import process_windows

_WINDOWS = sys.platform == "win32"


class EngineShutdown(BaseException):
    """Raised in the main thread when a shutdown signal arrives.

    A ``BaseException`` so ordinary ``except Exception`` fallbacks never
    swallow it. The orchestrator marks the active run killed, keeps the task
    resumable, releases its lease, and lets the CLI exit with status 130.
    """

    def __init__(self, signal_name: str) -> None:
        super().__init__(f"Shutdown requested ({signal_name}).")
        self.signal_name = signal_name


DEFAULT_TICK_SECONDS = 15.0
DEFAULT_GRACE_SECONDS = 5.0
STDERR_BUFFER_LINES = 4000

_EOF = object()

_registry_lock = threading.Lock()
_registry: set["ManagedProcess"] = set()
_handlers_installed = False
#: The task whose processes are being started in this context. A context
#: variable, so a task run on a thread of its own has a scope of its own.
_current_task: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "foreman_process_task", default=None
)
_previous_handlers: dict[int, Any] = {}


def popen_kwargs(
    *,
    cwd: str | Path,
    env: dict[str, str] | None = None,
    inherit_env: bool = True,
) -> dict[str, Any]:
    """Standard ``Popen`` keyword arguments for a managed child.

    Pipes on all three streams, UTF-8 text with replacement so an odd byte
    can never abort a run, line buffering, and a new session so the child
    leads its own process group. ``env`` is added to the engine's own
    environment, or with ``inherit_env=False`` is the child's whole
    environment (agent processes: see ``runner.env.agent_environment``).

    None is started on a copy of the database: what every runner starts it
    with is refused there.
    """

    refuse_on_a_copy()
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if _WINDOWS:
        # Created suspended: ``ManagedProcess`` puts it in its job, then
        # lets it run. A child started with these and never handed to a
        # ``ManagedProcess`` does not run.
        kwargs["creationflags"] = process_windows.CREATION_FLAGS
    else:
        kwargs["start_new_session"] = True
    if not inherit_env:
        kwargs["env"] = dict(env or {})
    elif env:
        kwargs["env"] = {**os.environ, **env}
    if _can_bind_child_to_parent():
        kwargs["preexec_fn"] = _die_with_parent
    return kwargs


_PR_SET_PDEATHSIG = 1


def _can_bind_child_to_parent() -> bool:
    """Whether a child started now can be told to stop when this process dies.

    Linux delivers the parent-death signal when the *thread* that started the
    child exits, so it is only safe from the main thread, whose exit is the
    process's exit. The engine starts its agents there.
    """

    return sys.platform.startswith("linux") and (
        threading.current_thread() is threading.main_thread()
    )


def _die_with_parent() -> None:
    """Run in the child before exec: SIGTERM this process if the engine dies.

    A handled SIGTERM or SIGINT already stops every child. This covers the
    exits no handler sees (SIGKILL, the out-of-memory killer, a crash), which
    would otherwise leave a full-permission agent working with nobody
    watching it. SIGTERM, not SIGKILL, so the agent can stop its own tools.
    """

    try:
        import ctypes

        ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_PDEATHSIG, int(signal.SIGTERM), 0, 0, 0)
    except Exception:  # noqa: BLE001 - never block the exec over a safety net
        pass


class ManagedProcess:
    """One child process with pumped streams, wall-clock ticks, and group kill."""

    def __init__(
        self,
        proc: Any,
        *,
        name: str = "child",
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        pump: bool = True,
        task_id: str | None = None,
    ) -> None:
        self.proc = proc
        self.name = name
        #: The task this process was started for: ``task_id`` when given,
        #: else the ``task_scope`` it was started in, else ``None`` (ended
        #: only by ``terminate_all``).
        self.task_id: str | None = task_id if task_id is not None else _current_task.get()
        self.tick_seconds = max(0.01, float(tick_seconds))
        self._stdout: queue.Queue[Any] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=STDERR_BUFFER_LINES)
        self._stderr_dropped = 0
        self._stderr_done = threading.Event()
        self._registered = False
        self._threads: list[threading.Thread] = []

        if pump and getattr(proc, "stdout", None) is not None:
            self._threads.append(
                threading.Thread(
                    target=self._pump_stdout, name=f"foreman-{name}-stdout", daemon=True
                )
            )
        else:
            self._stdout.put(_EOF)
        if pump and getattr(proc, "stderr", None) is not None:
            self._threads.append(
                threading.Thread(
                    target=self._pump_stderr, name=f"foreman-{name}-stderr", daemon=True
                )
            )
        else:
            self._stderr_done.set()
        for thread in self._threads:
            thread.start()

        guard = _start_group_guard(proc)
        self._guard_release: int | None = guard[0] if guard else None
        self._guard: subprocess.Popen[bytes] | None = guard[1] if guard else None
        #: Windows: the job the child and everything it starts are in.
        self._job: process_windows.Job | None = None
        if _WINDOWS and isinstance(proc, subprocess.Popen):
            self._job = process_windows.job_for(proc)
            if not process_windows.resume(proc):
                # It would wait for ever, and so would its step.
                _call_quietly(proc, "kill")

        with _registry_lock:
            _registry.add(self)
        self._registered = True

    # ── stream pumps ──────────────────────────────────────────────────────

    def _pump_stdout(self) -> None:
        try:
            for line in _iter_stream(self.proc.stdout):
                self._stdout.put(line)
        except Exception as exc:  # noqa: BLE001 - surfaced to the consumer
            self._stdout.put(exc)
        finally:
            self._stdout.put(_EOF)

    def _pump_stderr(self) -> None:
        try:
            for line in _iter_stream(self.proc.stderr):
                if len(self._stderr) == self._stderr.maxlen:
                    self._stderr_dropped += 1
                self._stderr.append(line.rstrip("\n"))
        except Exception:  # noqa: BLE001 - stderr is best effort
            pass
        finally:
            self._stderr_done.set()

    # ── reading ───────────────────────────────────────────────────────────

    def iter_lines(self) -> Iterator[str | None]:
        """Yield stdout lines as they arrive and ``None`` after each silent tick.

        Stops at end of stream. A read error on the pump thread is re-raised
        here so the caller sees it on its own thread.
        """

        while True:
            line = self.readline(timeout=self.tick_seconds)
            if line is None:
                yield None
                continue
            if line == "":
                return
            yield line

    def readline(self, *, timeout: float | None) -> str | None:
        """Return the next stdout line, ``""`` at end of stream, ``None`` on timeout."""

        try:
            item = self._stdout.get(timeout=timeout)
        except queue.Empty:
            return None
        if item is _EOF:
            self._stdout.put(_EOF)  # keep EOF sticky for later readers
            return ""
        if isinstance(item, BaseException):
            raise item
        return str(item)

    def stderr_text(self, *, wait_seconds: float = 1.0) -> str:
        """Return drained stderr, waiting briefly for the pump to finish."""

        self._stderr_done.wait(wait_seconds)
        text = "\n".join(self._stderr)
        if self._stderr_dropped:
            text = (
                f"[... {self._stderr_dropped} earlier stderr lines dropped ...]\n{text}"
            )
        return text.strip()

    # ── lifecycle ─────────────────────────────────────────────────────────

    def poll(self) -> int | None:
        poll = getattr(self.proc, "poll", None)
        if callable(poll):
            return poll()
        return getattr(self.proc, "returncode", None)

    def is_running(self) -> bool:
        return self.poll() is None

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            if timeout is None:
                return self.proc.wait()
            return self.proc.wait(timeout=timeout)
        except TypeError:  # fakes without a timeout parameter
            return self.proc.wait()
        except subprocess.TimeoutExpired:
            return None
        except OSError:
            return self.poll()

    def terminate(self, *, grace_seconds: float = DEFAULT_GRACE_SECONDS) -> None:
        """SIGTERM the process group, escalating to SIGKILL after the grace period.

        On Windows: Ctrl-Break to the child, then the end of its job.
        """

        if not self.is_running():
            self._unregister()
            return
        if _WINDOWS and isinstance(self.proc, subprocess.Popen):
            if not process_windows.interrupt(self.proc):
                self.kill()
                return
        elif not _signal_group(self.proc, signal.SIGTERM):
            _call_quietly(self.proc, "terminate")
        deadline = time.monotonic() + max(0.0, grace_seconds)
        while self.is_running() and time.monotonic() < deadline:
            time.sleep(0.05)
        if self.is_running():
            self.kill()
            return
        self._unregister()

    def kill(self) -> None:
        """SIGKILL the process group immediately and reap the child."""

        if not self._kill_group():
            _call_quietly(self.proc, "kill")
        self.wait(timeout=DEFAULT_GRACE_SECONDS)
        self._unregister()

    def _kill_group(self) -> bool:
        """End the child and everything it started, now. False when only the child can be reached."""

        if not _WINDOWS:
            return _signal_group(self.proc, signal.SIGKILL)
        if self._job is not None:
            return self._job.terminate()
        return isinstance(self.proc, subprocess.Popen) and process_windows.kill_tree(self.proc)

    def close(self) -> None:
        """Stop the child if it is still running and leave the registry."""

        if self.is_running():
            self.terminate()
            return
        # The child has exited, but anything it left running in its process
        # group (a dev server, a watcher) would outlive the run and hold
        # ports and worktree files.
        _kill_leftover_group(self.proc)
        self._unregister()

    def _unregister(self) -> None:
        if self._registered:
            with _registry_lock:
                _registry.discard(self)
            self._registered = False
        self._release_group_guard()
        job, self._job = self._job, None
        if job is not None:
            # What the child left running goes with it, as a process group's
            # leftovers do (``_kill_leftover_group``).
            job.close()
        self._release_streams()

    def _release_group_guard(self) -> None:
        """Tell the guard its group was settled by us, so it stands down."""

        fd, self._guard_release = self._guard_release, None
        if fd is None:
            return
        try:
            os.write(fd, b"x")
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        guard, self._guard = self._guard, None
        if guard is not None:
            # It exits as soon as it reads the byte; reaped here, it leaves
            # no zombie behind.
            try:
                guard.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass

    def _release_streams(self) -> None:
        """Close the child's pipes once it has exited and the pumps are done."""

        if self.is_running():
            return
        for thread in self._threads:
            thread.join(timeout=1.0)
        for name in ("stdin", "stdout", "stderr"):
            stream = getattr(self.proc, name, None)
            close = getattr(stream, "close", None)
            if stream is None or not callable(close) or getattr(stream, "closed", False):
                continue
            try:
                close()
            except (OSError, ValueError):
                pass


# ── shutdown handling ────────────────────────────────────────────────────


def live_processes() -> int:
    """Return how many managed processes are currently registered."""

    with _registry_lock:
        return len(_registry)


@contextmanager
def task_scope(task_id: str) -> Iterator[None]:
    """Key every process started inside this block by ``task_id``.

    The orchestrator runs each task inside one, so ``terminate_task`` can end
    one task's processes and leave another task's running.
    """

    token = _current_task.set(task_id)
    try:
        yield
    finally:
        _current_task.reset(token)


def current_task() -> str | None:
    """The task of the enclosing ``task_scope``, if any."""

    return _current_task.get()


def live_processes_for(task_id: str) -> int:
    """Return how many managed processes are registered for ``task_id``."""

    with _registry_lock:
        return sum(1 for managed in _registry if managed.task_id == task_id)


def terminate_all(*, grace_seconds: float = DEFAULT_GRACE_SECONDS) -> int:
    """Terminate every registered process group. Returns how many were signalled.

    For a shutdown and a lost lock: everything the engine started goes.
    """

    with _registry_lock:
        processes = list(_registry)
    return _terminate(processes, grace_seconds=grace_seconds)


def terminate_task(task_id: str, *, grace_seconds: float = DEFAULT_GRACE_SECONDS) -> int:
    """Terminate the process groups started for one task. Returns how many were signalled.

    For a user's Stop and a steer: another task's processes keep running.
    """

    with _registry_lock:
        processes = [managed for managed in _registry if managed.task_id == task_id]
    return _terminate(processes, grace_seconds=grace_seconds)


def _terminate(processes: list["ManagedProcess"], *, grace_seconds: float) -> int:
    for managed in processes:
        try:
            managed.terminate(grace_seconds=grace_seconds)
        except Exception:  # noqa: BLE001 - shutdown must not raise
            pass
    return len(processes)


def install_shutdown_handlers() -> bool:
    """Install SIGTERM / SIGINT / SIGHUP handlers that stop children and raise ``EngineShutdown``.

    Only the main thread may install handlers; returns False when called from
    elsewhere so callers can proceed without them. Idempotent.
    """

    global _handlers_installed
    raise_shutdowns()
    if _handlers_installed:
        return True
    if threading.current_thread() is not threading.main_thread():
        return False
    # SIGHUP is what a closed terminal or a dropped SSH session sends.
    shutdown_signals = [signal.SIGTERM, signal.SIGINT]
    # SIGBREAK is Windows' Ctrl-Break, and what closing the console sends.
    for name in ("SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            shutdown_signals.append(getattr(signal, name))
    for signum in shutdown_signals:
        _previous_handlers[signum] = signal.signal(signum, _handle_shutdown_signal)
    atexit.register(terminate_all)
    _handlers_installed = True
    return True


def reset_shutdown_handlers() -> None:
    """Restore the handlers that were in place before ``install_shutdown_handlers``."""

    global _handlers_installed
    _shutting_down.clear()
    raise_shutdowns()
    if not _handlers_installed:
        return
    for signum, previous in _previous_handlers.items():
        try:
            signal.signal(signum, previous if previous is not None else signal.SIG_DFL)
        except (ValueError, OSError):
            pass
    _previous_handlers.clear()
    _handlers_installed = False


#: Set when a shutdown signal arrives: the signal reaches the main thread
#: only, and a task running in another thread (a place, ADR-0051) learns from
#: this that its agent was ended by a shutdown, not that it failed.
_shutting_down = threading.Event()


def shutting_down() -> bool:
    """Whether a shutdown signal has been handled in this process."""

    return _shutting_down.is_set()


def note_shutdown() -> None:
    """Say the engine is stopping, before its processes are ended from another thread.

    For an engine that stops on something other than a signal (a lost lock):
    its tasks running outside the main thread then settle as stopped.
    """

    _shutting_down.set()


def clear_shutdown_note() -> None:
    """Forget a noted shutdown: an engine that goes on starts a new pass."""

    _shutting_down.clear()


def raise_if_shutting_down() -> None:
    """Raise ``EngineShutdown`` when a shutdown signal has been handled.

    A step running outside the main thread asks this when its process ends,
    so a process the shutdown killed is not taken for a failed step.
    """

    # The main thread was told by the signal itself, where it was.
    if _shutting_down.is_set() and threading.current_thread() is not threading.main_thread():
        raise EngineShutdown("shutdown")


class _HeldShutdowns:
    """Whether a shutdown signal is noted instead of raised, and the one noted last."""

    holding = False
    noted: str | None = None


def hold_shutdowns() -> None:
    """From here on a shutdown signal is noted, not raised.

    For a program that is ending already: raised in the middle of its last
    writes, a signal would lose them and turn a clean end into a traceback.
    """

    _HeldShutdowns.holding = True


def raise_shutdowns() -> None:
    """Raise ``EngineShutdown`` at a signal again, and forget the one noted."""

    _HeldShutdowns.holding = False
    _HeldShutdowns.noted = None


def held_shutdown() -> str | None:
    """The signal that arrived since :func:`hold_shutdowns`, by name."""

    return _HeldShutdowns.noted


def _handle_shutdown_signal(signum: int, _frame: Any) -> None:
    try:
        name = signal.Signals(signum).name
    except ValueError:
        name = str(signum)
    # Said before the processes are ended, so no thread sees one end first.
    _shutting_down.set()
    terminate_all(grace_seconds=2.0)
    if _HeldShutdowns.holding:
        _HeldShutdowns.noted = name
        return
    raise EngineShutdown(name)


# ── helpers ───────────────────────────────────────────────────────────────


def _iter_stream(stream: Any) -> Iterator[str]:
    readline = getattr(stream, "readline", None)
    if callable(readline):
        while True:
            line = readline()
            if not line:
                return
            yield line
        return
    if hasattr(stream, "__iter__"):
        yield from stream
        return
    read = getattr(stream, "read", None)
    if callable(read):
        text = read()
        if text:
            yield from str(text).splitlines(keepends=True)


#: Runs in a process of its own for each child group. It holds the read end of
#: a pipe whose write end only the worker has. If the worker dies by SIGKILL,
#: the out-of-memory killer or a crash, the pipe reaches end of file and the
#: guard kills the agent's group and every process it saw below the agent.
#: Claude Code starts each tool command in a session of its own, outside the
#: agent's group, so the guard looks at the agent's process tree every two
#: seconds while it waits and kills what it saw, even a tool whose agent
#: already died (a process is matched by its pid and start time, so a reused
#: pid is never hit). A tool started in the last two seconds before the worker
#: died may be missed; under the systemd unit its control group catches it. A
#: byte means the worker settled the group itself.
_GROUP_GUARD_SOURCE = """
import os, select, signal, sys
root, fd = int(sys.argv[1]), int(sys.argv[2])

def stat(pid):
    try:
        with open("/proc/%d/stat" % pid, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    fields = data[data.rindex(b")") + 2:].split()
    return int(fields[1]), fields[19]

def tree():
    children = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            found = stat(int(name))
            if found is not None:
                children.setdefault(found[0], []).append((int(name), found[1]))
    seen, stack = {}, [root]
    while stack:
        for pid, start in children.get(stack.pop(), ()):
            if pid not in seen:
                seen[pid] = start
                stack.append(pid)
    return seen

def alive(pid, start):
    found = stat(pid)
    return found is not None and found[1] == start

seen = {}
while True:
    seen = {pid: start for pid, start in seen.items() if alive(pid, start)}
    seen.update(tree())
    ready = select.select([fd], [], [], 2.0)[0]
    if ready:
        if os.read(fd, 1) == b"x":
            sys.exit(0)
        break
    try:
        os.killpg(root, 0)
    except ProcessLookupError:
        sys.exit(0)
    except PermissionError:
        pass
seen.update(tree())
try:
    os.killpg(root, signal.SIGKILL)
except OSError:
    pass
for pid, start in seen.items():
    if alive(pid, start):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
"""


def _start_group_guard(proc: Any) -> tuple[int, subprocess.Popen[bytes]] | None:
    """Start the guard for a real child's process group; return the release fd and the guard."""

    if not isinstance(proc, subprocess.Popen) or not sys.platform.startswith("linux"):
        return None
    pid = proc.pid
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpgrp():
        return None
    read_fd, write_fd = os.pipe()
    try:
        guard = subprocess.Popen(  # noqa: S603 - fixed argv
            [sys.executable, "-I", "-c", _GROUP_GUARD_SOURCE, str(pid), str(read_fd)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            pass_fds=(read_fd,),
            start_new_session=True,
        )
    except OSError:
        os.close(write_fd)
        return None
    finally:
        os.close(read_fd)
    return write_fd, guard


def _kill_leftover_group(proc: Any) -> None:
    """SIGKILL what remains of an exited child's process group, if anything.

    Only for a real ``Popen`` child, which ``popen_kwargs`` starts as the
    leader of its own session: its group id is its pid, and that id stays
    reserved while any member of the group is alive.
    """

    if not isinstance(proc, subprocess.Popen) or _WINDOWS:
        return
    pid = proc.pid
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpgrp():
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        return


def _signal_group(proc: Any, sig: signal.Signals) -> bool:
    """Signal the child's process group. Returns False when that is not possible."""

    pid = getattr(proc, "pid", None)
    if _WINDOWS or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    if pgid != pid:
        # Not a session leader: the child shares a group with us, and killing
        # that group would kill this engine. Fall back to the single process.
        return False
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return True
    except (PermissionError, OSError):
        return False
    return True


def _call_quietly(proc: Any, method_name: str) -> None:
    method = getattr(proc, method_name, None)
    if not callable(method):
        return
    try:
        method()
    except OSError:
        pass
