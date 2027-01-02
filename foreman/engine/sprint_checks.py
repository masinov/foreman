"""A check a sprint's workflow runs on the default branch's head (ADR-0053 decision 1, FOR-280, FOR-309).

A command step (``_builtin:command``) or a test step (``_builtin:run_tests``)
in a sprint's workflow checks what the sprint's tasks merged: the default
branch's head. It runs as a task's runs (``engine/builtins/command.py``, the
same implementation and the same records), wherever the project says its
tests (``tests_run_on``) or steps (``steps_run_on``) run:

- **Its own tree.** On the server it runs in a tree of its own at the default
  branch's head, provisioned as a review's tree is (``WorktreeManager.check_tree``):
  never in the tree the engine merges in, nor in any task's. On a worker the
  server packs that commit as a bundle and the worker runs it in a throwaway
  copy of the default branch's head, under the project's ``worker_labels``.
- **The sprint's records.** Its run belongs to the sprint's workflow
  instance (no task, FOR-278), its events to that run, and its result
  (``tests.result``, ``command.result``) is a fact of the sprint's instance,
  written with the event that records it.
- **Its resources.** A check step that declares ``needs`` takes and holds
  those resources under the sprint's workflow instance for the length of the
  check (renewed on a timer, given back on exit), waiting in turn when
  another task or sprint holds them, and pinning the worker step to the
  worker whose resource it took.

``SprintSteps`` (``mutations/sprint_workflow.py``) moves the sprint and
calls :meth:`SprintCheckRunner.run` when it is at such a step.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..definitions.workflows import COMMAND_ROLE, RUN_TESTS_ROLE, WorkflowStep
from ..domain.models import Project, Run, Sprint, utc_now_text
from ..domain.workflow_instances import SprintPlace
from ..history.records import RunRecords
from ..repo.worktrees import WorktreeError, WorktreeManager
from ..store import ForemanStore
from .builtins import BuiltinExecutor
from .builtins.base import BuiltinEventRecord
from .day_limit import DayLimit
from .holds import sprint_block_over
from .leasing import ResourceLeaseHeartbeat, TaskLeases
from .step_facts import ENGINE_BACKEND, earlier_tests_of, facts_of_engine_event
from .step_resources import StepResources, StepResourcesError
from .unstable_tests import UnstableTests


class _SprintHeldError(Exception):
    """A person blocked the sprint (or workspace) while its check was running or waiting."""


@dataclass(frozen=True, slots=True)
class CheckEnd:
    """How a sprint's check ended: ``success``, ``failure``, ``waiting``, or ``blocked``."""

    outcome: str
    detail: str
    run_id: str | None = None
    #: The commit it ran on: the default branch's head when its tree was made.
    commit: str | None = None


class SprintCheckRunner:
    """Runs a sprint's command or test step in a tree of its own, and records it as the sprint's."""

    def __init__(
        self,
        store: ForemanStore,
        records: RunRecords,
        *,
        executor: BuiltinExecutor | None = None,
        interrupt_poll: Callable[[], None] | None = None,
        leases: TaskLeases | None = None,
        holder_id: str | None = None,
        day_limit: DayLimit | None = None,
    ) -> None:
        self.store = store
        self.records = records
        self.day_limit = day_limit or DayLimit(store, records)
        self.executor = executor or BuiltinExecutor()
        #: Raises to end the command (an engine's shutdown).
        self.interrupt_poll = interrupt_poll
        self.leases = leases or TaskLeases(
            store, holder_id or "sprint-check", heartbeat_seconds=0.0
        )
        self.step_resources = StepResources(store, leases=self.leases, records=records)

    def run(self, project: Project, sprint: Sprint, place: SprintPlace, step: WorkflowStep) -> CheckEnd:
        """Run ``step`` on the default branch's head; record its run, its events and its fact."""

        spent = self.day_limit.reached(project)
        if spent is not None:
            return CheckEnd(outcome="waiting", detail=spent.sentence())
        try:
            hold = self.step_resources.take_for_sprint(project, sprint, place, step)
        except StepResourcesError as exc:
            return CheckEnd(outcome="blocked", detail=str(exc))
        if not hold.ready:
            return CheckEnd(
                outcome="waiting",
                detail=f"Step {step.id} waits for its resources: {hold.reason}.",
            )

        heartbeat: ResourceLeaseHeartbeat | None = None
        if (
            hold.token is not None
            and self.leases.heartbeat_seconds > 0
        ):
            heartbeat = ResourceLeaseHeartbeat(
                db_path=self.store.location,
                project_id=project.id,
                instance_id=place.instance.id,
                holder_id=self.leases.holder_id,
                lease_token=hold.token,
                interval_seconds=self.leases.heartbeat_seconds,
            )
            heartbeat.start()

        try:
            return self._run_with_resources(project, sprint, place, step, has_resources=hold.token is not None)
        finally:
            if heartbeat is not None:
                heartbeat.stop()
            self.step_resources.give_back_for_sprint(place.instance.id, hold.token)

    def _run_with_resources(
        self,
        project: Project,
        sprint: Sprint,
        place: SprintPlace,
        step: WorkflowStep,
        *,
        has_resources: bool,
    ) -> CheckEnd:
        # A run or worker step an engine left running when it stopped (killed,
        # or shut down mid-check) is settled: the sprint is still at its step,
        # which runs again.
        now = utc_now_text()
        self.store.close_instance_worker_steps(place.instance.id, now)
        for stale in self.store.list_runs(instance_id=place.instance.id, status="running"):
            self.records.complete_run(
                stale,
                status="killed",
                outcome="error",
                detail="The engine stopped while this step ran; the sprint runs it again.",
            )
        run = Run(
            id=f"run-{sprint.id[:24]}-{step.id[:24]}-{time.time_ns()}",
            task_id=None,
            project_id=project.id,
            role_id=step.role,
            workflow_step=step.id,
            agent_backend=ENGINE_BACKEND,
            status="running",
            started_at=now,
            created_at=now,
            instance_id=place.instance.id,
        )
        self.store.save_run(run)
        if has_resources:
            self.store.note_run_on_resource_leases(instance_id=place.instance.id, run_id=run.id)
        visit = place.visit_number(step.id)
        self.records.emit_event(
            run, "workflow.step_started", {"step": step.id, "visit": visit, "sprint_id": sprint.id}
        )
        started = time.monotonic()

        def record(event_record: BuiltinEventRecord) -> None:
            payload = {**event_record.payload, "schema_version": event_record.schema_version}
            self.records.emit_event(
                run,
                event_record.event_type,
                payload,
                facts=lambda event: facts_of_engine_event(
                    place,
                    run,
                    event,
                    step=step.id,
                    visit=visit,
                    earlier_tests=earlier_tests_of(self.store, place),
                ),
            )

        def poll() -> None:
            if self.interrupt_poll is not None:
                self.interrupt_poll()
            held = sprint_block_over(self.store, sprint)
            if held is not None:
                raise _SprintHeldError(held.reason or "the sprint was blocked")

        commit: str | None = None
        try:
            with WorktreeManager(project).check_tree(sprint.id) as (tree, commit):
                result = self._execute(project, place, step, tree, record, interrupt_poll=poll)
            outcome, detail = result.outcome, result.detail
        except _SprintHeldError as exc:
            detail = f"The sprint was blocked while {step.id!r} ran: {exc}"
            self.records.complete_run(
                run,
                status="killed",
                outcome="error",
                detail=detail,
                duration_ms=int((time.monotonic() - started) * 1000),
                commit_sha=commit,
            )
            return CheckEnd(outcome="blocked", detail=detail, run_id=run.id, commit=commit)
        except WorktreeError as exc:
            outcome = "blocked"
            detail = f"The tree to run {step.id!r} in could not be made: {exc}"
        except BaseException as exc:
            self.records.complete_run(
                run,
                status="killed",
                outcome="error",
                detail=str(exc) or type(exc).__name__,
                duration_ms=int((time.monotonic() - started) * 1000),
                commit_sha=commit,
            )
            raise
        if outcome not in {"success", "failure"}:
            outcome = "blocked"
        self.records.complete_run(
            run,
            status="completed",
            outcome=outcome,
            detail=detail,
            duration_ms=int((time.monotonic() - started) * 1000),
            commit_sha=commit,
        )
        if step.role == RUN_TESTS_ROLE and outcome == "success":
            UnstableTests(self.store, self.records).report(
                project, run, owner_id=place.owner_id, owner_kind=place.owner_kind
            )
        return CheckEnd(outcome=outcome, detail=detail, run_id=run.id, commit=commit)

    def _execute(
        self,
        project: Project,
        place: SprintPlace,
        step: WorkflowStep,
        tree: Path,
        record: Callable[[BuiltinEventRecord], None],
        *,
        interrupt_poll: Callable[[], None] | None = None,
    ):
        if step.role == RUN_TESTS_ROLE:
            return self.executor._run_tests(
                project=project,
                working_dir=tree,
                instance_id=place.instance.id,
                store=self.store,
                step_id=step.id,
                event_recorder=record,
                interrupt_poll=interrupt_poll,
            )
        assert step.role == COMMAND_ROLE, step.role
        return self.executor._command(
            project=project,
            working_dir=tree,
            command=step.command,
            timeout_seconds=step.timeout_seconds,
            instance_id=place.instance.id,
            store=self.store,
            step_id=step.id,
            event_recorder=record,
            interrupt_poll=interrupt_poll,
        )


__all__ = ["CheckEnd", "SprintCheckRunner"]
