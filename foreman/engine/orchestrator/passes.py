"""A project pass: the next task, one at a time, and the commands read between tasks.

With one place (``parallel_tasks = 1``, the default) the engine runs one
task at a time (ADR-0039). A task waiting for a user's decision at a gate
holds its place, which is the queue: no other task starts until it is
decided, and then it is carried on before anything else. A task that asked
a question, or is blocked, gives the place back: the tasks that depend on it
or conflict with it wait, every other one goes on, and once answered or
unblocked it is carried on before anything new starts. A block of the
project's scope holds the queue (ADR-0053 decision 6). With several places
the pass is ``places.PlacesPass``'s: a task at a gate holds its place, not
the queue (ADR-0051, amending ADR-0039 rule 1).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from ..review_findings import ReviewFindings
from ...definitions.backends import next_step_backend
from ...definitions.sprint_workflow import SprintWorkflowError
from ...definitions.workflows import WorkflowLoadError
from ...domain.errors import EngineCommandInterrupt, FencedWriteError, TaskStoppedInterrupt
from ...domain.holds import Hold, cuts_running_step, task_hold
from ...domain.models import (
    Project,
    Task,
)
from ...runner import process
from ...runner.process import EngineShutdown
from ..errors import (
    DefinitionsUnusableError,
    LeaseLostError,
    OrchestratorError,
    QuotaPauseError,
    TaskExecutionError,
)
from ..holds import hold_of, sprint_block_over
from ...mutations.sprint_workflow import MORE_TASKS
from ..selection import describe_unmet_dependencies
from ..limits import (
    resolve_project_settings,
)
from ..results import (
    DAY_LIMIT,
    UNUSABLE_DEFINITIONS,
    ProjectRunResult,
    quota_run_result,
)
from .places import PlacesPass

#: How long the agent's process group is given to die after a user's Stop.
STOP_TERMINATE_GRACE_SECONDS = 2.0


def describe_hold(hold: Hold) -> str:
    """One line on a hold, for a run result or a rejected request."""

    if hold.kind == "block":
        return f"the {hold.scope} is blocked ({hold.reason})"
    if hold.kind == "blocking":
        return f"it is being blocked ({hold.reason})"
    return f"paused by {hold.by}" if hold.by else "paused"


class ProjectPass(PlacesPass):
    """Running a project pass."""

    def _waits_for_backend(self, spent: set[str]) -> Callable[[Task], bool] | None:
        """The selector's test of a task: does its next step need a spent backend?

        None when no resident engine keeps waits (``backend_available``). The
        spent backends it meets are added to ``spent``, for the pass to say
        what the tasks left wait for.
        """

        return self._waits_for_backend_in(self.backend_available, spent)

    def _waits_for_backend_in(
        self,
        available: Callable[[str], bool] | None,
        spent: set[str],
    ) -> Callable[[Task], bool] | None:
        """``_waits_for_backend`` with the test of a backend given (a pass with places has its own)."""

        if available is None:
            return None

        def waits(task: Task) -> bool:
            workflow = self.task_workflow(task)
            if workflow is None:
                return False
            backend = next_step_backend(workflow, self.roles, task)
            if backend is None or available(backend):
                return False
            spent.add(backend)
            return True

        return waits

    def _waits_for_resources(
        self, project: Project, said: dict[str, str]
    ) -> Callable[[Task], bool]:
        """The selector's test of a task part-way: does its step still wait for resources?

        What each one waits for is put in ``said``, by the task's key, for
        the pass to say.
        """

        def waits(task: Task) -> bool:
            workflow = self.task_workflow(task)
            if workflow is None:
                return False
            reason = self.runner.step_resources.still_waits(
                project, task, workflow, backend_of=self.runner.step_backend
            )
            if reason is None:
                return False
            said[task.task_key or task.id] = reason
            return True

        return waits

    def _poll_commands(self, task_id: str) -> None:
        """Give a user's Stop, and the resident engine, a chance to interrupt this task.

        A user who stopped the task (a pause with mode ``now``, ADR-0043)
        gets the running step cut: that task's process groups are ended (no
        other task's) and
        ``TaskStoppedInterrupt`` settles the run as killed on the way out.
        Otherwise the resident engine reads its commands and raises
        ``EngineCommandInterrupt`` when one needs the step stopped. Any
        *other* exception is deliberately not caught: a poll that cannot read
        the database is a broken control channel, and hiding it would leave a
        user's Stop silently ignored.
        """

        task = self.store.get_task(task_id)
        if task is not None and cuts_running_step(task):
            process.terminate_task(task_id, grace_seconds=STOP_TERMINATE_GRACE_SECONDS)
            raise TaskStoppedInterrupt(task_id, requested_by=task.paused_by)
        if self.command_poll is not None:
            self.command_poll(task_id)

    def run_project(
        self,
        project_id: str,
        *,
        task_id: str | None = None,
        maintenance: bool = True,
    ) -> ProjectRunResult:
        """Run one project's active workflow until no runnable task remains.

        ``maintenance`` controls the once-per-startup housekeeping (retention
        pruning and crash recovery). A resident engine passes ``False`` on an
        idle wake: nothing has executed since the last pass, so re-pruning and
        re-scanning for orphans on every wake would be pure load.

        A stored role or workflow that cannot be used is a result, not an
        error (``UNUSABLE_DEFINITIONS``): the pass starts nothing, a person
        has been told once, and a later pass goes on once it is corrected.

        On a copy of the database it raises ``DatabaseCopyError`` before the
        housekeeping, which removes worktrees.
        """

        self.store.refuse_on_a_copy()
        try:
            return self._run_project(project_id, task_id=task_id, maintenance=maintenance)
        except DefinitionsUnusableError as exc:
            return self._held_by_definitions(project_id, exc)
        except (SprintWorkflowError, WorkflowLoadError):
            # The sprint reached a workflow that cannot be used (the next one
            # was started): the check of a pass's start says so, if it is that.
            project = self.store.get_project(project_id)
            found = self._read_unusable(project)[0] if project is not None else ()
            if not found:
                raise
            self._tell_unusable(project, found)
            return self._held_by_definitions(project_id, DefinitionsUnusableError(found))

    @staticmethod
    def _held_by_definitions(
        project_id: str,
        exc: DefinitionsUnusableError,
        executed: Sequence[str] = (),
        blocked: Sequence[str] = (),
    ) -> ProjectRunResult:
        """A pass that starts nothing more because stored definitions cannot be used."""

        return ProjectRunResult(
            project_id=project_id,
            executed_task_ids=tuple(executed),
            blocked_task_ids=tuple(blocked),
            stop_reason=UNUSABLE_DEFINITIONS,
            detail=str(exc),
        )

    def _run_project(self, project_id: str, *, task_id: str | None, maintenance: bool) -> ProjectRunResult:
        """:meth:`run_project`, raising what keeps the project from running."""

        project = self.store.get_project(project_id)
        if project is None:
            raise OrchestratorError(f"Unknown project {project_id!r}.")
        settings = resolve_project_settings(project)
        # The project's workflow is checked before any task runs: it is the
        # one a task's first step pins. Each task then runs through its own.
        self._load_workflow_for_project(project)
        self.task_worktrees.preflight(project)
        if maintenance:
            # A merge whose review findings a restart left uncollected, before
            # retention prunes the verdicts it reads (ADR-0045 section 2,
            # rule 5). It never raises: one task's error stops nothing else.
            ReviewFindings(self.store, self.records).collect_waiting(project)
            # Nor does this: a finished task whose worktree a stopped engine
            # had not removed, or not forgotten, read from runs retention prunes.
            self.recovery.finish_done_tasks(project)
            self.retention.prune_old_history(project, settings=settings)
            self.recovery.recover_orphaned_tasks(project.id)
            self.task_worktrees.remove_stale_sandboxes(project)

        # The active sprint has its instance, and is back at its tasks when
        # work was added at its decision to finish (ADR-0053 decision 1).
        self.sprints.adopt(project)
        places = self.places_for(project)
        executed_task_ids: list[str] = []
        blocked_task_ids: list[str] = []
        if task_id is not None:
            task = self.store.get_task(task_id)
            if task is None or task.project_id != project.id:
                raise OrchestratorError(
                    f"Task {task_id!r} does not belong to project {project.id!r}."
                )
            # A request to run a task does not pass a user's hold (ADR-0043).
            hold = hold_of(self.store, task)
            if hold is not None:
                return ProjectRunResult(
                    project_id=project.id,
                    executed_task_ids=(),
                    blocked_task_ids=(),
                    stop_reason="held",
                    detail=f"{task.task_key or task.id} is held: {describe_hold(hold)}",
                )
            # Nor the day's limit, which only a person raises.
            spent = self.day_limit.reached(project)
            if spent is not None:
                return ProjectRunResult(
                    project_id=project.id,
                    executed_task_ids=(),
                    blocked_task_ids=(),
                    stop_reason=DAY_LIMIT,
                    detail=spent.sentence(),
                )
            # Nor does it pass what the task waits for: Run next changes the
            # order, never the dependencies (FOR-224).
            waits = describe_unmet_dependencies(self.store, task) if task.status == "todo" else None
            if waits is not None:
                return ProjectRunResult(
                    project_id=project.id,
                    executed_task_ids=(),
                    blocked_task_ids=(),
                    stop_reason="waiting",
                    detail=f"{waits}; it starts once they are done.",
                )
            if places > 1:
                # "Run next" takes the next free place, and waits for one
                # (ADR-0051, amending ADR-0039 rule 5).
                return self._run_in_places(project, places=places, requested=[task.id])
            # Acquire the lease before running; skip if task is already leased
            # by another orchestrator.
            if self.leases.acquire(task, project) is None:
                raise OrchestratorError(
                    f"Task {task_id!r} is already leased by another orchestrator."
                )
            try:
                completed = self._run_task_isolated(project, task)
            except QuotaPauseError as exc:
                return quota_run_result(project, exc, executed_task_ids, blocked_task_ids)
            executed_task_ids.append(completed.id)
            if completed.status == "blocked":
                blocked_task_ids.append(completed.id)
            return ProjectRunResult(
                project_id=project.id,
                executed_task_ids=tuple(executed_task_ids),
                blocked_task_ids=tuple(blocked_task_ids),
                stop_reason="task_complete",
            )

        if places > 1:
            return self._run_in_places(project, places=places)

        # A planned sprint waits for a user to start it, or for Foreman to
        # finish the sprint before it where the project lets Foreman finish
        # sprints; a block on either holds it (ADR-0043).
        stop_reason = "idle"
        detail = ""
        #: The backends whose spent usage window a task waits for.
        spent_backends: set[str] = set()
        #: What each task that waits for its step's resources waits for.
        resource_waits: dict[str, str] = {}
        while True:
            if (
                executed_task_ids
                and self.yield_between_tasks is not None
                and self.yield_between_tasks()
            ):
                stop_reason = "yielded"
                break
            # What a person changed since the last task is used from here (FOR-F174).
            try:
                project = self._project_now(project)
            except DefinitionsUnusableError as exc:
                return self._held_by_definitions(project.id, exc, executed_task_ids, blocked_task_ids)
            places = self.places_for(project)
            if places > 1:
                # The project runs several tasks at once from now on.
                rest = self._run_in_places(project, places=places)
                rest.executed_task_ids = (*executed_task_ids, *rest.executed_task_ids)
                rest.blocked_task_ids = (*blocked_task_ids, *rest.blocked_task_ids)
                return rest
            spent = self.day_limit.reached(project)
            if spent is not None:
                # Nothing new starts, of a task or of the sprint itself.
                stop_reason, detail = DAY_LIMIT, spent.sentence()
                break
            waiting = self._task_at_a_gate(project)
            if waiting is not None:
                # One task at a time (ADR-0039): a task at a gate holds the
                # one place, and nothing else starts until a user decides.
                # The decision is a database write, which wakes a resident
                # engine, and the decided task then comes first.
                self.selector.explain_waits(project, [waiting])
                stop_reason = "waiting_for_decision"
                detail = f"{waiting.task_key or waiting.id} waits for a decision."
                break
            resource_waits.clear()
            # Tasks run only while the sprint is at a tasks step.
            task = (
                self.selector.select_next_task(
                    project,
                    waits_for_backend=self._waits_for_backend(spent_backends),
                    waits_for_resources=self._waits_for_resources(project, resource_waits),
                )
                if self.sprints.runs_tasks(project)
                else None
            )
            if task is not None:
                try:
                    completed = self._run_task_isolated(project, task)
                except QuotaPauseError as exc:
                    return quota_run_result(
                        project, exc, executed_task_ids, blocked_task_ids
                    )
                executed_task_ids.append(completed.id)
                if completed.status == "blocked":
                    blocked_task_ids.append(completed.id)
                continue

            # No runnable task — check sprint state.
            ended = self._sprint_end_reason(project)
            if ended is None:
                # Autonomous mode: next sprint now active — keep looping.
                continue
            stop_reason, detail = ended
            if stop_reason == "blocked":
                # Nothing more can start: say what holds it, a block of the
                # project's scope or a question waiting for an answer.
                held = self._queue_held_outcome(project)
                asked = self._tasks_waiting_for_a_person(project)
                if held is not None:
                    stop_reason, detail = held
                elif asked:
                    keys = ", ".join(task.task_key or task.id for task in asked)
                    stop_reason = "waiting_for_decision"
                    detail = f"{keys} {'waits' if len(asked) == 1 else 'wait'} for a decision."
            if stop_reason == "waiting" and spent_backends:
                detail = (
                    "The steps left need a backend whose usage window "
                    f"is spent ({', '.join(sorted(spent_backends))}): "
                    "they run when it resets."
                )
            if resource_waits and stop_reason in {"waiting", "blocked"}:
                said = "; ".join(f"{key} waits for {why}" for key, why in resource_waits.items())
                detail = f"{detail} {said}.".strip() if detail else f"{said}."
            break

        return ProjectRunResult(
            project_id=project.id,
            executed_task_ids=tuple(executed_task_ids),
            blocked_task_ids=tuple(blocked_task_ids),
            stop_reason=stop_reason,
            detail=detail,
        )

    def _sprint_end_reason(self, project: Project) -> tuple[str, str] | None:
        """Why a pass that can start nothing more ends, from the sprint's place in its workflow.

        Moves the sprint on where no person is needed (``SprintSteps.advance``):
        its tasks step ends once every task is done or cancelled, the
        decision to finish is the setting's under ``sprint_completion=auto``,
        and the close runs. Returns None when that started the next sprint:
        the pass goes on with it.
        """

        sprint = self.store.get_active_sprint(project.id)
        if sprint is not None and sprint_block_over(self.store, sprint) is not None:
            # A blocked sprint, or workspace, holds what comes after it
            # too: it is not finished and the next one does not start.
            return "held", ""
        if sprint is not None:
            result = self.sprints.advance(project, sprint)
            if result == MORE_TASKS:
                # A step created tasks and the sprint is back at them: run them.
                return None
            if result != "tasks":
                detail = self.sprints.last_wait_detail if result == "waiting" else ""
                return None if result is None else (result, detail)
        remaining = self.store.list_tasks(sprint_id=sprint.id) if sprint is not None else []
        if any(t.status == "blocked" for t in remaining):
            return "blocked", ""
        if any(t.status in {"todo", "in_progress"} and task_hold(t) is not None for t in remaining):
            return "held", ""
        if any(t.status in {"todo", "in_progress"} for t in remaining):
            return "waiting", ""
        return "idle", ""

    def _task_at_a_gate(self, project: Project) -> Task | None:
        """The active sprint's task stopped at a gate for a user's decision, if any.

        With one place it holds the queue. A task that asked a question, or
        is blocked, does not: it gives its place back and still counts in
        what conflicts (ADR-0053 decision 6). A user's pause releases the
        queue (ADR-0043): the decision is still recorded, and the task
        carries on when it is resumed.
        """

        gates = self._tasks_at_gate(project)
        return gates[0] if gates else None

    def _run_task_isolated(
        self,
        project: Project,
        task: Task,
    ) -> Task:
        """Run one task, tagging any failure with the task it belongs to.

        Shutdown and lease loss are engine-level events and pass through
        untouched. Everything else — ``OrchestratorError``, ``GitError``, an
        unexpected exception — is re-raised as :class:`TaskExecutionError` so
        the caller knows which task to block instead of guessing.
        """

        try:
            return self.run_task(project, task)
        except (
            EngineCommandInterrupt,
            EngineShutdown,
            KeyboardInterrupt,
            LeaseLostError,
            QuotaPauseError,
            TaskExecutionError,
        ):
            raise
        except FencedWriteError as exc:
            # A write refused after a takeover is a lost lease, not an engine
            # error to block the task for: the task is another engine's.
            self.leases.forget(task.id)
            raise LeaseLostError(
                f"Lease on task {task.id!r} lapsed or was taken over by another "
                f"engine; this engine's write was refused and it stops. {exc}"
            ) from exc
        except Exception as exc:
            raise TaskExecutionError(task.id, exc) from exc
