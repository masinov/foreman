"""A command run for a step, where the step runs (ADR-0047 section 4).

``CommandRunner`` is what a worker starts for a step whose backend is
``command``: the project's test command, sent by the server's test step when
the project's tests run on a worker. It is an ``AgentRunner`` so that it
travels the worker protocol as a harness does, with ``AgentRunConfig.prompt``
holding the command line and ``timeout_seconds`` its limit. It yields the
command's output a line at a time and, at the end, how it ended and the
JUnit reports it wrote.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .base import AgentEvent, AgentRunConfig, PreflightError
from .process import ManagedProcess, popen_kwargs

#: The backend name of a step that is a command, not a harness.
COMMAND_BACKEND = "command"
#: The variable that names the directory a test command writes its JUnit
#: reports to (ADR-0035).
REPORT_DIR_ENV = "FOREMAN_TEST_REPORT_DIR"
#: The variable that names the task's base commit (the single merge base of
#: the task's head and the project's default branch), when one is known.
TASK_BASE_ENV = "FOREMAN_TASK_BASE"

STARTED = "command.started"
OUTPUT = "command.output"
FINISHED = "command.finished"

#: The reports sent back are bounded: the most files, and the most bytes in all.
MAX_REPORT_FILES = 200
MAX_REPORT_BYTES = 4 * 1024 * 1024
#: A line of output longer than this is cut.
MAX_LINE_CHARS = 8000
#: How often a silent command is looked at for its time limit.
TICK_SECONDS = 2.0


def shell_command(command: str, *, windows: bool | None = None) -> tuple[Any, dict[str, Any]]:
    """What to start for a command line: the arguments, and ``Popen``'s own.

    A login ``bash`` on POSIX, as the server's test step uses. Windows'
    command interpreter on Windows, where a project's command is written
    for it (`dotnet test ...`).
    """

    if os.name == "nt" if windows is None else windows:
        return command, {"shell": True}
    return ["bash", "-lc", command], {}


def collected_reports(directory: Path) -> tuple[dict[str, str], list[str]]:
    """The XML files under ``directory`` by relative name, and what was left out and why."""

    reports: dict[str, str] = {}
    problems: list[str] = []
    size = 0
    for path in sorted(directory.rglob("*.xml")):
        name = path.relative_to(directory).as_posix()
        if len(reports) >= MAX_REPORT_FILES:
            problems.append(f"{name}: left out, more than {MAX_REPORT_FILES} report files")
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            problems.append(f"{name}: could not be read ({exc})")
            continue
        if size + len(text) > MAX_REPORT_BYTES:
            problems.append(f"{name}: left out, the reports pass {MAX_REPORT_BYTES} bytes")
            continue
        size += len(text)
        reports[name] = text
    return reports, problems


def restore_reports(reports: dict[str, Any], directory: Path) -> None:
    """Write reports a worker sent into ``directory``, never outside it."""

    root = directory.resolve()
    for name, text in reports.items():
        target = (root / str(name)).resolve()
        if root not in target.parents or target.suffix != ".xml":
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(text), encoding="utf-8")


class CommandRunner:
    """Runs one command line in the step's working directory."""

    def __init__(self, *, tick_seconds: float = TICK_SECONDS, clock: Any = time.monotonic) -> None:
        self.tick_seconds = tick_seconds
        self._clock = clock

    def run(self, config: AgentRunConfig) -> Iterator[AgentEvent]:
        command = config.prompt.strip()
        if not command:
            raise PreflightError("The step names no command to run.")
        report_dir = Path(tempfile.mkdtemp(prefix="foreman-test-report-"))
        arguments, shell = shell_command(command)
        kwargs = popen_kwargs(
            cwd=config.working_dir, env={**config.env, REPORT_DIR_ENV: str(report_dir)}
        )
        if TASK_BASE_ENV not in config.env and isinstance(kwargs.get("env"), dict):
            # Never inherit an ambient value from the host environment when the
            # server did not name a single base (or ran a sprint step).
            kwargs["env"].pop(TASK_BASE_ENV, None)
        # One stream, in the order it was written; nothing is typed at it.
        kwargs.update(stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, **shell)
        try:
            proc = subprocess.Popen(arguments, **kwargs)  # noqa: S603 - the project's own command
        except OSError as exc:
            shutil.rmtree(report_dir, ignore_errors=True)
            raise PreflightError(f"The command could not be started: {exc}") from exc
        managed = ManagedProcess(proc, name="command", tick_seconds=self.tick_seconds)
        started = self._clock()
        timed_out = False
        try:
            yield AgentEvent(
                STARTED,
                {"command": command, "working_dir": str(config.working_dir),
                 "timeout_seconds": config.timeout_seconds},
            )  # fmt: skip
            for line in managed.iter_lines():
                if config.timeout_seconds > 0 and self._clock() - started > config.timeout_seconds:
                    timed_out = True
                    managed.kill()
                    break
                if line is None:
                    yield AgentEvent("agent.tick")
                    continue
                yield AgentEvent(OUTPUT, {"text": line.rstrip("\r\n")[:MAX_LINE_CHARS]})
            exit_code = None if timed_out else managed.wait(timeout=30)
            reports, problems = collected_reports(report_dir)
            yield AgentEvent(
                FINISHED,
                {
                    "exit_code": exit_code,
                    "timed_out": timed_out,
                    "duration_seconds": round(max(self._clock() - started, 0.0), 1),
                    "reports": reports,
                    "report_problems": problems,
                },
            )
        finally:
            # Also when the step was stopped: the command and what it started end.
            managed.close()
            shutil.rmtree(report_dir, ignore_errors=True)
