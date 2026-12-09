"""``_builtin:command`` and ``_builtin:run_tests``: a command, run and recorded.

A command step runs the command its workflow names (ADR-0053 decision 4).
The test step is a command step whose command is the project's
``test_command`` and which also reads the test report (ADR-0035). Both go
through ``_run_recorded``: one implementation, entered through the three
calls of ``foreman.engine.commands`` wherever the command runs.

A pass of the same command on the same commit is not run again (ADR-0054
decision 5): its record is read, and the step's own record says so.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ...domain.facts import Fact
from ...domain.models import Project, Task
from ...domain.settings import settings_of
from ...domain.transitions import OVERRIDE
from ...store import ForemanStore
from ..commands import (
    CommandEnd,
    CommandExecutor,
    CommandNotStarted,
    CommandOutput,
    CommandRequest,
    ServerCommands,
    WorkerCommands,
    head_of,
    is_the_commit,
    run_to_end,
)
from .base import BuiltinEventRecord, BuiltinExecutorBase, BuiltinResult
from .test_report import read_reports

DEFAULT_TEST_TIMEOUT_SECONDS = 1800
#: A command step that names no ``timeout_seconds`` gets the tests' default.
DEFAULT_COMMAND_TIMEOUT_SECONDS = DEFAULT_TEST_TIMEOUT_SECONDS

#: How many of the output's last lines a step's detail and event keep.
OUTPUT_TAIL_LINES = 200


@dataclass(frozen=True, slots=True)
class _Kind:
    """What differs between the tests and a command step: the records' names and the words."""

    started: str
    output: str
    run: str
    #: The fact the run's event is the record of (``step_facts.COMMAND_RESULT_FACTS``).
    fact: str
    #: The process's name among the engine's children.
    name: str
    #: "the tests": what a wait for a worker is said about.
    what: str
    #: "The tests": what could not be sent or run.
    subject: str
    #: "Test command": what timed out.
    timed_out: str
    #: "Tests": what passed or failed, with the two words for it.
    ended: str
    passed: str
    failed: str
    #: What a task with no checkout has none of: "to test".
    no_checkout: str
    #: Whether the command's JUnit reports are read (ADR-0035).
    reads_report: bool


_TESTS = _Kind(
    started="engine.test_started",
    output="engine.test_output",
    run="engine.test_run",
    fact="tests.result",
    name="tests",
    what="the tests",
    subject="The tests",
    timed_out="Test command",
    ended="Tests",
    passed="passed",
    failed="failed",
    no_checkout="to test",
    reads_report=True,
)
_COMMAND = _Kind(
    started="engine.command_started",
    output="engine.command_output",
    run="engine.command_run",
    fact="command.result",
    name="command",
    what="the command",
    subject="The command",
    timed_out="Command",
    ended="Command",
    passed="succeeded",
    failed="failed",
    no_checkout="to run it in",
    reads_report=False,
)


def _combine_output(stdout: str, stderr: str) -> str:
    stdout = stdout.strip()
    stderr = stderr.strip()
    if stdout and stderr:
        return f"{stdout}\n{stderr}"
    return stdout or stderr


def _tail_lines(text: str, limit: int) -> str:
    if not text:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-limit:])


def _digest(output: str) -> str:
    return "sha256:" + hashlib.sha256(output.encode("utf-8", errors="replace")).hexdigest()


class CommandStep(BuiltinExecutorBase):
    """Running a command for a step: the project's tests, or the command a step names."""

    def _run_tests(
        self,
        *,
        project: Project,
        working_dir: Path,
        task: Task | None = None,
        store: ForemanStore | None = None,
        step_id: str | None = None,
        event_recorder: Callable[[BuiltinEventRecord], None] | None = None,
        interrupt_poll: Callable[[], None] | None = None,
    ) -> BuiltinResult:
        """The test step: the project's ``test_command``, where its tests run."""

        settings = settings_of(project)
        command = settings.test_command.strip()
        if not command:
            # Nothing a developer's step can change: the task waits for a
            # person, and Unblock runs this step again (FOR-236).
            detail = (
                "The project has no test command, so the tests could not be run. "
                f"Set one (`foreman config {project.id} --set test_command=...`) "
                "and unblock the task: it goes on from its test step."
            )
            record = BuiltinEventRecord(
                event_type=_TESTS.run,
                payload={
                    "command": command,
                    "exit_code": None,
                    "stdout": "",
                    "stderr": "",
                    "output_tail": detail,
                },
            )
            if event_recorder is not None:
                event_recorder(record)
                return BuiltinResult(outcome="blocked", detail=detail)
            return BuiltinResult(outcome="blocked", detail=detail, events=(record,))
        return self._run_recorded(
            _TESTS,
            project=project,
            task=task,
            store=store,
            step_id=step_id,
            command=command,
            timeout_seconds=settings.test_timeout_seconds,
            on_a_worker=settings.tests_run_on == "worker",
            # The tests are a check of the commit, always.
            reads_record=True,
            working_dir=working_dir,
            event_recorder=event_recorder,
            interrupt_poll=interrupt_poll,
        )

    def _command(
        self,
        *,
        project: Project,
        working_dir: Path,
        command: str | None,
        timeout_seconds: int | None = None,
        once_per_commit: bool = False,
        task: Task | None = None,
        store: ForemanStore | None = None,
        step_id: str | None = None,
        event_recorder: Callable[[BuiltinEventRecord], None] | None = None,
        interrupt_poll: Callable[[], None] | None = None,
    ) -> BuiltinResult:
        """A command step: the command its workflow names, where the project's steps run.

        ``once_per_commit`` is the workflow saying the command's result
        depends only on the commit; without it the command always runs.
        """

        line = (command or "").strip()
        if not line:
            # A workflow whose command step names none is refused where it is
            # loaded; one that reaches here was not loaded through that.
            return BuiltinResult(
                outcome="blocked",
                detail=f"Step {step_id or '?'} names no command to run.",
            )
        settings = settings_of(project)
        return self._run_recorded(
            _COMMAND,
            project=project,
            task=task,
            store=store,
            step_id=step_id,
            command=line,
            timeout_seconds=(
                DEFAULT_COMMAND_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
            ),
            on_a_worker=settings.steps_run_on == "worker",
            reads_record=once_per_commit,
            working_dir=working_dir,
            event_recorder=event_recorder,
            interrupt_poll=interrupt_poll,
        )

    def _run_recorded(
        self,
        kind: _Kind,
        *,
        project: Project,
        task: Task | None,
        store: ForemanStore | None,
        step_id: str | None,
        command: str,
        timeout_seconds: int,
        on_a_worker: bool,
        reads_record: bool,
        working_dir: Path,
        event_recorder: Callable[[BuiltinEventRecord], None] | None,
        interrupt_poll: Callable[[], None] | None,
    ) -> BuiltinResult:
        """Run ``command`` where it runs, stream its output, and record how it ended.

        ``reads_record`` is for a command whose result depends only on the
        commit: a pass of it on this commit is read, not produced again.
        ``interrupt_poll`` raising (a person's Stop) ends the command and
        what it started, and lets the exception through.
        """

        settings = settings_of(project)
        emitted_events: list[BuiltinEventRecord] = []

        def emit(event_type: str, payload: dict[str, Any]) -> None:
            record = BuiltinEventRecord(event_type=event_type, payload=payload)
            if event_recorder is not None:
                event_recorder(record)
            else:
                emitted_events.append(record)

        def said(output: CommandOutput) -> None:
            emit(kind.output, {"command": command, "stream": output.stream, "text": output.text})

        on_a_worker = on_a_worker and store is not None and task is not None
        # A worker runs in a copy of the commit. On the server the command
        # runs in the task's tree, and a tree with changes that are not
        # committed is not the commit: what runs there is recorded as such,
        # and is neither read from nor replaced by a record.
        head = None if on_a_worker else head_of(working_dir)
        uncommitted = head is not None and not is_the_commit(working_dir)
        if reads_record and not uncommitted:
            earlier = self._earlier_pass(
                kind,
                store=store,
                project=project,
                task=task,
                step_id=step_id,
                command=command,
                working_dir=working_dir,
                on="worker" if on_a_worker else None,
            )
            if earlier is not None:
                return self._read_from(kind, earlier, command, working_dir, emit, emitted_events)

        executor: CommandExecutor
        if on_a_worker:
            assert store is not None and task is not None
            executor = WorkerCommands(
                store, project_id=project.id, task_id=task.id, labels=settings.worker_labels
            )
        else:
            executor = ServerCommands(name=kind.name)
        started: dict[str, Any] = {
            "command": command,
            "timeout_seconds": timeout_seconds,
            "working_dir": str(working_dir),
        }
        if on_a_worker:
            started["on"] = "worker"
        # A fresh directory outside the working copy, so a report left from
        # an earlier run is never counted and nothing lands in the branch.
        report_dir = (
            Path(tempfile.mkdtemp(prefix="foreman-test-report-")) if kind.reads_report else None
        )
        request = CommandRequest(
            command=command,
            working_dir=working_dir,
            timeout_seconds=timeout_seconds,
            report_dir=report_dir,
            what=kind.what,
        )
        try:
            # A worker that stops answering has not failed the command: it is
            # sent to a worker again, as an agent's step is.
            attempts = settings.max_infra_retries + 1 if on_a_worker else 1
            for attempt in range(1, attempts + 1):
                try:
                    end = run_to_end(
                        executor,
                        request,
                        on_started=lambda: emit(kind.started, dict(started)),
                        on_output=said,
                        interrupt_poll=interrupt_poll,
                    )
                except CommandNotStarted as exc:
                    detail = (
                        f"{kind.subject} could not be sent to a worker: {exc} {kind.no_checkout}."
                    )
                    return BuiltinResult(
                        outcome="blocked", detail=detail, events=tuple(emitted_events)
                    )
                # Each attempt is recorded, a lost one too: what was sent and came of it.
                if head is not None and end.ran and not uncommitted:
                    # A command that moved the branch or changed the files git
                    # tracks did not show the commit it started on as it is.
                    # What it left beside them (a report, a build) is no change.
                    uncommitted = end.head_sha != head or not is_the_commit(
                        working_dir, untracked=False
                    )
                result = self._ended(
                    kind,
                    end,
                    request,
                    uncommitted=uncommitted,
                    emit=emit,
                    emitted_events=emitted_events,
                )
                if not end.lost or attempt == attempts:
                    return result
                said(
                    CommandOutput(
                        "foreman",
                        f"{end.problem} Sending {kind.what} to a worker again "
                        f"(attempt {attempt + 1} of {attempts}).",
                    )
                )
            raise AssertionError("unreachable: the last attempt returns")
        finally:
            if report_dir is not None:
                shutil.rmtree(report_dir, ignore_errors=True)

    def _ended(
        self,
        kind: _Kind,
        end: CommandEnd,
        request: CommandRequest,
        *,
        uncommitted: bool = False,
        emit: Callable[[str, dict[str, Any]], None],
        emitted_events: list[BuiltinEventRecord],
    ) -> BuiltinResult:
        """Record how the command ended and say it as the step's outcome."""

        command = request.command
        output = _combine_output(end.stdout, end.stderr)
        output_tail = _tail_lines(output, OUTPUT_TAIL_LINES)
        payload: dict[str, Any] = {"command": command, "working_dir": str(request.working_dir)}
        if uncommitted:
            payload["uncommitted"] = True
        if end.on:
            payload.update(on=end.on, worker=end.worker)
        if not end.ran:
            # A worker that is lost, or a command that could not be started:
            # the task waits for a person. That is not the command failing.
            where = " on a worker" if end.on else ""
            detail = f"{kind.subject} could not be run{where}: {end.problem}"
            payload.update(
                exit_code=None,
                passed=False,
                timed_out=False,
                duration_seconds=end.duration_seconds,
                head_sha=end.head_sha,
                stdout=end.stdout,
                stderr=end.stderr,
                output_tail=detail,
            )
            if kind.reads_report:
                payload.update(report=None, report_problems=[])
            emit(kind.run, payload)
            return BuiltinResult(outcome="blocked", detail=detail, events=tuple(emitted_events))

        report = None
        report_problems: list[str] = []
        if kind.reads_report and request.report_dir is not None:
            report, report_problems = read_reports(request.report_dir)
            report_problems = [*report_problems, *end.report_problems]
        counted = f" {report.words()}." if report is not None else ""
        where = ""
        if end.on:
            where = f" on the worker {end.worker}" if end.worker else " on a worker"
        if end.timed_out:
            outcome = "failure"
            detail = (
                f"{kind.timed_out} timed out after {request.timeout_seconds}s{where} and was killed."
                + counted
            )
        else:
            outcome = "success" if end.exit_code == 0 else "failure"
            verdict = kind.passed if end.exit_code == 0 else kind.failed
            detail = (
                f"{kind.ended} {verdict} in {end.duration_seconds:.1f}s{where} "
                f"(exit {end.exit_code})." + counted
            )
        detail += f"\n\n{output_tail}" if output_tail else ""
        payload.update(
            exit_code=end.exit_code,
            passed=end.exit_code == 0,
            timed_out=end.timed_out,
            duration_seconds=end.duration_seconds,
            head_sha=end.head_sha,
            stdout=end.stdout,
            stderr=end.stderr,
            output_tail=output_tail,
            output_digest=_digest(output),
        )
        if kind.reads_report:
            # How many tests ran, from the JUnit reports the command wrote;
            # null when it wrote none Foreman could read.
            payload.update(
                report=report.as_payload() if report is not None else None,
                report_problems=report_problems,
            )
        emit(kind.run, payload)
        return BuiltinResult(outcome=outcome, detail=detail, events=tuple(emitted_events))

    def _earlier_pass(
        self,
        kind: _Kind,
        *,
        store: ForemanStore | None,
        project: Project,
        task: Task | None,
        step_id: str | None,
        command: str,
        working_dir: Path,
        on: str | None,
    ) -> Fact | None:
        """The engine's own pass of ``command`` on the commit ``working_dir`` is at, if on record.

        The same command, in the same place (the server, a worker), on the
        same commit, and the latest run of it there: a failure after a pass
        retires the pass. None when a person sent the task to this step: a
        move made by hand asks for the step to be done, not for its record
        (ADR-0054 decision 5).
        """

        if store is None or task is None:
            return None
        head = head_of(working_dir)
        if not head:
            return None
        if step_id:
            entered = [move for move in store.transitions(task.id) if move.to_step == step_id]
            if entered and entered[-1].made_by == OVERRIDE:
                return None
        for fact in store.command_results(project.id, kind.fact, head):
            value = fact.value if isinstance(fact.value, dict) else {}
            if value.get("command") != command or (value.get("on") or None) != on:
                continue
            # The latest run of this command here says what is known of the commit.
            passed = value.get("exit_code") == 0 and not value.get("timed_out")
            return fact if passed and not value.get("uncommitted") else None
        return None

    def _read_from(
        self,
        kind: _Kind,
        earlier: Fact,
        command: str,
        working_dir: Path,
        emit: Callable[[str, dict[str, Any]], None],
        emitted_events: list[BuiltinEventRecord],
    ) -> BuiltinResult:
        """End the step from an earlier pass on this commit, saying that it was read."""

        value = dict(earlier.value)
        head = earlier.subject.commit or ""
        detail = (
            f"{kind.ended} {kind.passed} on {head[:8]} already "
            f"(step {earlier.step or '?'}, {earlier.at}): not run again."
        )
        emit(kind.output, {"command": command, "stream": "foreman", "text": detail})
        payload: dict[str, Any] = {
            "command": command,
            "working_dir": str(working_dir),
            "exit_code": 0,
            "passed": True,
            "timed_out": False,
            "duration_seconds": 0.0,
            "head_sha": head,
            "stdout": "",
            "stderr": "",
            "output_tail": detail,
            "output_digest": value.get("output_digest"),
            "reused_from": {"run_id": earlier.run_id, "step": earlier.step, "at": earlier.at},
        }
        if value.get("on"):
            payload.update(on=value.get("on"), worker=value.get("worker"))
        if kind.reads_report:
            payload.update(report=value.get("counts"), report_problems=[])
        emit(kind.run, payload)
        return BuiltinResult(outcome="success", detail=detail, events=tuple(emitted_events))
