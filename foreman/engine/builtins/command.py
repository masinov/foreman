"""``_builtin:command`` and ``_builtin:run_tests``: a command, run and recorded.

A command step runs the command its workflow names (ADR-0053 decision 4).
The test step is a command step whose command is the project's
``test_command`` and which also reads the test report (ADR-0035). Both go
through ``_run_recorded``: one implementation, entered through the three
calls of ``foreman.engine.commands`` wherever the command runs.

A step that is entered runs. Whether a result on record spares a run is the
workflow's to say, in its routes; neither step decides it (ADR-0054 decision 5).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ...domain.chosen_tests import command_for
from ...domain.models import Project, Task
from ...domain.plan_checks import not_matched_text, not_passed_text
from ...domain.plan_checks_before import headline, sent_back, sent_back_line
from ...domain.settings import TEST_POSTGRES_URL_ENV, settings_of
from ...repo.git import (
    GitError,
    branch_exists,
    commits_behind,
    files_at,
    head_sha,
    is_worktree_clean,
    read_file_at,
    sync_branch_with_base,
)
from ...store import ForemanStore
from ...store.postgres_container import PostgresContainer, sweep_stale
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
    task_base_of,
)
from ..plan import latest_plan, plan_fields
from ..plan_checks import Lookup, PlanChecks
from ..step_postgres import NoTestPostgres, postgres_environment, step_postgres
from .adr_references import refuse_code_references
from .base import BuiltinEventRecord, BuiltinExecutorBase, BuiltinResult, _task_worktree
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
    #: Whether it runs code an agent wrote, and so with the mark of an agent's step.
    runs_agent_code: bool
    #: Whether it is a plan's checks before the work, which must fail: the reports say how it
    #: ended, not the command's exit.
    must_fail: bool = False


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
    runs_agent_code=True,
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
    runs_agent_code=False,
)
#: A plan's checks, run on the planner's commit before the work starts.
_CHECKS_BEFORE = _Kind(
    started="engine.command_started",
    output="engine.command_output",
    run="engine.plan_checks_run",
    fact="tests.plan_checks_before",
    name="plan-checks",
    what="the plan's checks",
    subject="The plan's checks",
    # How it ended is said by ``domain/plan_checks_before.py``, not in these words.
    timed_out="",
    ended="",
    passed="",
    failed="",
    no_checkout="to run them in",
    reads_report=True,
    runs_agent_code=True,
    must_fail=True,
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


def _plan_checks(
    project: Project, task: Task | None, store: ForemanStore | None
) -> Callable[[str], PlanChecks | None]:
    """What gives the test checks of the task's applied plan, for the commit tested; None when it has none.

    The plan is read now, and the repository only for a plan with such a check.
    """

    found = None
    if task is not None and store is not None:
        runs = store.list_runs(task_id=task.id)
        if any(plan_fields(run.record) for run in runs):
            found = latest_plan(runs, store.list_events(task_id=task.id))
    if found is None or task is None:
        return lambda commit: None
    run, fields = found
    frozen = task.frozen.files

    def at(commit: str) -> PlanChecks | None:
        if not any(entry.get("check") == "test" for entry in fields.get("criteria") or []):
            return None
        try:
            files = files_at(project.repo_path, commit)
        except GitError:
            files = None
        return PlanChecks.of(
            run.id,
            fields,
            files=files,
            read=lambda path: read_file_at(project.repo_path, commit, path),
            frozen=frozen,
        )

    return at


def _digest(output: str) -> str:
    return "sha256:" + hashlib.sha256(output.encode("utf-8", errors="replace")).hexdigest()


class CommandStep(BuiltinExecutorBase):
    """Running a command for a step: the project's tests, or the command a step names."""

    #: Makes the Postgres the test step of a project that asks for one runs against; replaced in tests.
    postgres_container_factory: Callable[[], PostgresContainer] = staticmethod(PostgresContainer.private)
    #: Removes the containers of steps whose engine died; replaced in tests.
    sweep_stale_postgres: Callable[[], int] = staticmethod(sweep_stale)

    def _run_tests(
        self,
        *,
        project: Project,
        working_dir: Path,
        task: Task | None = None,
        instance_id: str | None = None,
        store: ForemanStore | None = None,
        step_id: str | None = None,
        event_recorder: Callable[[BuiltinEventRecord], None] | None = None,
        interrupt_poll: Callable[[], None] | None = None,
        merges: bool | None = None,
        routes_conflict: bool = True,
    ) -> BuiltinResult:
        """The test step: the project's ``test_command``, where its tests run.

        For a task whose workflow merges into the default branch, a task branch
        behind the default branch is brought up to date in the task's own
        worktree first so the tests run on the merged commit (and a conflict
        returns to develop without running the tests). Code that names a new
        ADR by the file name the merge changes is a failure, said before the
        tests run (ADR-0040). A test check of the task's plan that is not in
        the report as passed is a failure, whatever the command's exit
        (ADR the-plans-checks-are-in-the-test-report). ``routes_conflict``
        false says the workflow sends a conflict nowhere from this step: it
        is recorded, and the tests run on the branch as it is.
        """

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
        pre_events: list[BuiltinEventRecord] = []
        if task is not None and task.branch_name and merges is not False:
            stopped = self._sync_branch_before_tests(
                project=project,
                task=task,
                working_dir=working_dir,
                step_id=step_id,
                routes_conflict=routes_conflict,
                event_recorder=event_recorder,
                emitted_events=pre_events,
            )
            if stopped is not None:
                return stopped
            refused = self._code_names_a_new_adr(project, task, step_id or "test")
            if refused is not None:
                events = (*pre_events, *refused.events)
                if event_recorder is not None:
                    for record in events:
                        event_recorder(record)
                    events = ()
                return BuiltinResult(outcome=refused.outcome, detail=refused.detail, events=events)
        return self._run_recorded(
            _TESTS,
            project=project,
            task=task,
            instance_id=instance_id,
            store=store,
            step_id=step_id,
            command=command,
            timeout_seconds=settings.test_timeout_seconds,
            on_a_worker=settings.tests_run_on == "worker",
            working_dir=working_dir,
            event_recorder=event_recorder,
            interrupt_poll=interrupt_poll,
            pre_events=tuple(pre_events),
            plan_checks=_plan_checks(project, task, store),
        )

    @staticmethod
    def _code_names_a_new_adr(project: Project, task: Task, step_id: str) -> BuiltinResult | None:
        """The refusal of a branch whose code names a new ADR's file; None when git cannot say.

        The merge step looks again, and does not merge what it cannot read.
        """

        try:
            head = head_sha(project.repo_path, f"refs/heads/{task.branch_name}")
            return refuse_code_references(project, task, head, step_id=step_id) if head else None
        except (GitError, OSError):
            return None

    def _sync_branch_before_tests(
        self,
        *,
        project: Project,
        task: Task,
        working_dir: Path,
        step_id: str | None,
        routes_conflict: bool,
        event_recorder: Callable[[BuiltinEventRecord], None] | None,
        emitted_events: list[BuiltinEventRecord],
    ) -> BuiltinResult | None:
        """Bring a behind task branch up to date before running tests.

        Returns ``None`` when the branch is up to date or was cleanly merged
        (so the caller proceeds to run the tests on the updated worktree), or
        when it conflicts and the workflow routes no conflict from this step
        (the aborted merge left the worktree as it was; the event says so), or
        a ``BuiltinResult`` when a conflict or worktree problem stops the step
        before any test runs.
        """

        branch = task.branch_name or ""
        step = step_id or "test"

        def emit(event_type: str, payload: dict[str, Any]) -> None:
            record = BuiltinEventRecord(event_type=event_type, payload=payload)
            if event_recorder is not None:
                event_recorder(record)
            else:
                emitted_events.append(record)

        try:
            if not Path(project.repo_path).is_dir() or not branch_exists(project.repo_path, branch):
                return None
            behind = commits_behind(project.repo_path, branch, project.default_branch)
        except (GitError, OSError):
            return None
        if behind <= 0:
            return None

        task_dir = _task_worktree(project, task, working_dir)
        if task_dir is None:
            # The operator's checkout and the integration worktree are not
            # places to update a task branch (ADR-0012).
            return BuiltinResult(
                outcome="blocked",
                detail=(
                    f"Branch {branch!r} is {behind} commit(s) behind "
                    f"{project.default_branch!r} and the task has no worktree of its own "
                    "to update it in before tests."
                ),
                events=tuple(emitted_events),
            )
        if not is_worktree_clean(task_dir):
            return BuiltinResult(
                outcome="blocked",
                detail=(
                    f"Task worktree {task_dir} has uncommitted changes. Commit or discard "
                    f"them before updating branch {branch!r} against "
                    f"{project.default_branch!r} for tests."
                ),
                events=tuple(emitted_events),
            )

        sync = sync_branch_with_base(task_dir, branch, project.default_branch)
        if sync.success:
            emit(
                "engine.branch_sync",
                {
                    "step": step,
                    "branch": branch,
                    "target": project.default_branch,
                    **({"target_sha": sync.source_sha} if sync.source_sha else {}),
                    "mode": "test_update",
                    "commits_behind": behind,
                    "detail": sync.detail,
                },
            )
            return None
        if sync.conflict and not routes_conflict:
            emit(
                "engine.branch_sync_conflict",
                {
                    "step": step,
                    "branch": branch,
                    "target": project.default_branch,
                    **({"target_sha": sync.source_sha} if sync.source_sha else {}),
                    "mode": "test_update_conflict",
                    "commits_behind": behind,
                    "detail": (
                        f"The workflow has no `completion:conflict` transition from step {step!r}, "
                        "so the tests run on the branch as it is and the merge step meets the "
                        "conflict. Add that transition, to the step that reconciles the branch, "
                        "to have it resolved before the tests.\n\n"
                        f"{sync.detail}"
                    ),
                },
            )
            return None
        if sync.conflict:
            detail = (
                f"Merge conflict against {project.default_branch!r}. Reconcile branch "
                f"{branch!r} with the latest {project.default_branch!r}, then "
                "complete another develop pass. Conflict-resolution changes must go back "
                "through code review before merge.\n\n"
                f"{sync.detail}"
            )
            emit(
                "engine.merge_conflict",
                {
                    "step": step,
                    "branch": branch,
                    "target": project.default_branch,
                    **({"target_sha": sync.source_sha} if sync.source_sha else {}),
                    "error": sync.detail,
                },
            )
            return BuiltinResult(
                outcome="conflict",
                detail=detail,
                events=tuple(emitted_events),
            )
        emit(
            "engine.merge_failed",
            {
                "step": step,
                "branch": branch,
                "error": sync.detail,
            },
        )
        return BuiltinResult(
            outcome="blocked",
            detail=(
                f"Could not bring branch {branch!r} up to date with "
                f"{project.default_branch!r} before tests: {sync.detail}"
            ),
            events=tuple(emitted_events),
        )

    def _command(
        self,
        *,
        project: Project,
        working_dir: Path,
        command: str | None,
        timeout_seconds: int | None = None,
        task: Task | None = None,
        instance_id: str | None = None,
        store: ForemanStore | None = None,
        step_id: str | None = None,
        event_recorder: Callable[[BuiltinEventRecord], None] | None = None,
        interrupt_poll: Callable[[], None] | None = None,
    ) -> BuiltinResult:
        """A command step: the command its workflow names, where the project's steps run."""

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
            instance_id=instance_id,
            store=store,
            step_id=step_id,
            command=line,
            timeout_seconds=(
                DEFAULT_COMMAND_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
            ),
            on_a_worker=settings.steps_run_on == "worker",
            working_dir=working_dir,
            event_recorder=event_recorder,
            interrupt_poll=interrupt_poll,
        )

    def run_checks_before(
        self,
        *,
        project: Project,
        working_dir: Path,
        task: Task,
        store: ForemanStore,
        step_id: str,
        checks: PlanChecks,
        commit: str,
        event_recorder: Callable[[BuiltinEventRecord], None] | None = None,
        interrupt_poll: Callable[[], None] | None = None,
    ) -> BuiltinResult:
        """Run a plan's checks on the planner's ``commit``, before the work (ADR the-plans-checks-fail-before-the-work).

        With the project's ``chosen_tests_command``, by the rules the test
        step follows: where the tests run, their time limit, the mark of an
        agent's step. ``failure`` when a check did not fail; ``blocked`` when
        the command could not be run at all. Raises ``ValueError`` for a
        file's name that may not go in a command.
        """

        settings = settings_of(project)
        return self._run_recorded(
            _CHECKS_BEFORE,
            project=project,
            task=task,
            instance_id=None,
            store=store,
            step_id=step_id,
            command=command_for(settings.chosen_tests_command, checks.paths),
            timeout_seconds=settings.test_timeout_seconds,
            on_a_worker=settings.tests_run_on == "worker",
            working_dir=working_dir,
            event_recorder=event_recorder,
            interrupt_poll=interrupt_poll,
            # What ran on another commit says nothing of the planner's.
            plan_checks=lambda ran_on: checks if ran_on == commit else None,
        )

    def _run_recorded(
        self,
        kind: _Kind,
        *,
        project: Project,
        task: Task | None,
        instance_id: str | None,
        store: ForemanStore | None,
        step_id: str | None,
        command: str,
        timeout_seconds: int,
        on_a_worker: bool,
        working_dir: Path,
        event_recorder: Callable[[BuiltinEventRecord], None] | None,
        interrupt_poll: Callable[[], None] | None,
        pre_events: tuple[BuiltinEventRecord, ...] = (),
        plan_checks: Callable[[str], PlanChecks | None] = lambda commit: None,
    ) -> BuiltinResult:
        """Run ``command`` where it runs, stream its output, and record how it ended.

        A step that is entered runs: whether a result on record spares a
        run is the workflow's to say, in its routes (ADR-0054 decision 5).
        ``interrupt_poll`` raising (a person's Stop) ends the command and
        what it started, and lets the exception through.
        """

        settings = settings_of(project)
        emitted_events: list[BuiltinEventRecord] = list(pre_events)

        def emit(event_type: str, payload: dict[str, Any]) -> None:
            record = BuiltinEventRecord(event_type=event_type, payload=payload)
            if event_recorder is not None:
                event_recorder(record)
            else:
                emitted_events.append(record)

        def said(output: CommandOutput) -> None:
            emit(kind.output, {"command": command, "stream": output.stream, "text": output.text})

        on_a_worker = on_a_worker and store is not None and (task is not None or instance_id is not None)
        # A task's base commit is worked out on the server, where both HEAD
        # and the project's default branch are known. A sprint's step has no
        # task and gets no base.
        task_base = (
            task_base_of(working_dir, project.default_branch) if task is not None else None
        )
        # A worker runs in a copy of the commit. On the server the command
        # runs in the task's tree, and a tree with changes that are not
        # committed is not the commit: what runs there is recorded as such,
        # so that nothing reads its result as the commit's.
        head = None if on_a_worker else head_of(working_dir)
        uncommitted = head is not None and not is_the_commit(working_dir)

        executor: CommandExecutor
        if on_a_worker:
            assert store is not None and (task is not None or instance_id is not None)
            executor = WorkerCommands(
                store,
                project_id=project.id,
                task_id=task.id if task is not None else None,
                instance_id=instance_id,
                labels=settings.worker_labels,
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
        if task_base is not None:
            started["task_base"] = task_base
        # A fresh directory outside the working copy, so a report left from
        # an earlier run is never counted and nothing lands in the branch.
        report_dir = (
            Path(tempfile.mkdtemp(prefix="foreman-test-report-")) if kind.reads_report else None
        )
        given = ExitStack()
        env: dict[str, str] = {}
        if (
            kind.reads_report
            and not on_a_worker
            and settings.agent_test_postgres
            and not os.environ.get(TEST_POSTGRES_URL_ENV)
        ):
            # The run that counts must not skip what the agents could run. A
            # server the engine was started with is the operator's choice.
            try:
                login, _ = given.enter_context(
                    step_postgres(
                        f"{task.id if task is not None else instance_id}-{step_id or 'test'}",
                        make=self.postgres_container_factory,
                        sweep=self.sweep_stale_postgres,
                    )
                )
            except NoTestPostgres as exc:
                if report_dir is not None:
                    shutil.rmtree(report_dir, ignore_errors=True)
                return BuiltinResult(
                    outcome="blocked",
                    detail=f"{kind.subject} were not run. {exc}",
                    events=tuple(emitted_events),
                )
            env = postgres_environment(login)
        request = CommandRequest(
            command=command,
            env=env,
            working_dir=working_dir,
            timeout_seconds=timeout_seconds,
            report_dir=report_dir,
            task_base=task_base,
            runs_agent_code=kind.runs_agent_code,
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
                    plan_checks=plan_checks,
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
            given.close()
            if report_dir is not None:
                shutil.rmtree(report_dir, ignore_errors=True)

    def _ended(
        self,
        kind: _Kind,
        end: CommandEnd,
        request: CommandRequest,
        *,
        uncommitted: bool = False,
        plan_checks: Callable[[str], PlanChecks | None] = lambda commit: None,
        emit: Callable[[str, dict[str, Any]], None],
        emitted_events: list[BuiltinEventRecord],
    ) -> BuiltinResult:
        """Record how the command ended and say it as the step's outcome."""

        command = request.command
        output = _combine_output(end.stdout, end.stderr)
        output_tail = _tail_lines(output, OUTPUT_TAIL_LINES)
        payload: dict[str, Any] = {"command": command, "working_dir": str(request.working_dir)}
        if request.task_base is not None:
            payload["task_base"] = request.task_base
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
        of_the_plan: dict[str, Any] | None = None
        if kind.reads_report and request.report_dir is not None:
            # A run cut by its time limit says nothing of a check it did not reach,
            # but that a check of the plan did not end by itself before the work.
            says = end.head_sha and (kind.must_fail or not end.timed_out)
            checks = plan_checks(end.head_sha) if says else None
            lookup = Lookup()
            report, report_problems = read_reports(request.report_dir, checks, lookup)
            report_problems = [*report_problems, *end.report_problems]
            tests = report.tests if report is not None else None
            if checks is not None and kind.must_fail:
                before = checks.value_before(
                    lookup, tests=tests, unread=report_problems, timed_out=end.timed_out, uncommitted=uncommitted
                )
                payload["checks_before"] = before
            elif checks is not None:
                of_the_plan = checks.value(lookup, tests=tests, unread=report_problems)
        not_passed = not_passed_text(of_the_plan) if of_the_plan else ""
        counted = f" {report.words()}." if report is not None else ""
        where = ""
        if end.on:
            where = f" on the worker {end.worker}" if end.worker else " on a worker"
        if kind.must_fail:
            outcome = "failure" if sent_back(payload.get("checks_before")) else "success"
            detail = ""
        elif end.timed_out:
            outcome = "failure"
            detail = (
                f"{kind.timed_out} timed out after {request.timeout_seconds}s{where} and was killed."
                + counted
            )
        elif end.exit_code == 0 and not_passed:
            outcome = "failure"
            detail = (
                f"{kind.ended} {kind.failed}: the command ended well in {end.duration_seconds:.1f}s{where} "
                f"(exit 0), and a check of the plan did not pass." + counted
            )
        else:
            outcome = "success" if end.exit_code == 0 else "failure"
            verdict = kind.passed if end.exit_code == 0 else kind.failed
            detail = (
                f"{kind.ended} {verdict} in {end.duration_seconds:.1f}s{where} "
                f"(exit {end.exit_code})." + counted
            )
        if kind.must_fail:
            before = payload.get("checks_before")
            if before is None:
                said = f"The plan's checks ran on {str(end.head_sha)[:8]}, which is not the planner's commit."
            else:
                said = sent_back_line(before) if sent_back(before) else headline(before, end.head_sha)
            how = f"timed out after {request.timeout_seconds}s" if end.timed_out else f"exit {end.exit_code}"
            detail = f"{said}\n\nRan `{command}` in {end.duration_seconds:.1f}s{where} ({how}).{counted}"
        elif not_passed:
            detail += f"\n\n{not_passed}"
        elif of_the_plan and outcome == "success" and (unknown := not_matched_text(of_the_plan)):
            detail += f"\n\n{unknown}"
        detail += f"\n\n{output_tail}" if output_tail else ""
        payload.update(
            exit_code=end.exit_code,
            passed=outcome == "success",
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
        if of_the_plan is not None:
            payload["plan_checks"] = of_the_plan
        emit(kind.run, payload)
        return BuiltinResult(outcome=outcome, detail=detail, events=tuple(emitted_events))
