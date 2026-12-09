"""A check a sprint's workflow runs on the default branch's head (ADR-0053 decision 1, FOR-280).

A command step (``_builtin:command``) or a test step (``_builtin:run_tests``)
in a sprint's workflow checks what the sprint's tasks merged: the default
branch's head. It runs as a task's runs (``engine/builtins/command.py``, the
same implementation and the same records), with three differences:

- **Its own tree.** It runs in a tree of its own at the default branch's
  head, provisioned as a review's tree is (``WorktreeManager.check_tree``):
  never in the tree the engine merges in, nor in any task's.
- **The sprint's records.** Its run belongs to the sprint's workflow
  instance (no task, FOR-278), its events to that run, and its result
  (``tests.result``, ``command.result``) is a fact of the sprint's instance,
  written with the event that records it.
- **On the server.** A worker takes a task's steps; a sprint's check runs on
  the server for now, whatever ``tests_run_on`` or ``steps_run_on`` say.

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
from .step_facts import ENGINE_BACKEND, facts_of_engine_event


@dataclass(frozen=True, slots=True)
class CheckEnd:
    """How a sprint's check ended: ``success``, ``failure``, or ``blocked`` when it could not run."""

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
    ) -> None:
        self.store = store
        self.records = records
        self.executor = executor or BuiltinExecutor()
        #: Raises to end the command (an engine's shutdown).
        self.interrupt_poll = interrupt_poll

    def run(self, project: Project, sprint: Sprint, place: SprintPlace, step: WorkflowStep) -> CheckEnd:
        """Run ``step`` on the default branch's head; record its run, its events and its fact."""

        # A run an engine left running when it stopped (killed, or shut down
        # mid-check) is settled: the sprint is still at its step, which runs again.
        for stale in self.store.list_runs(instance_id=place.instance.id, status="running"):
            self.records.complete_run(
                stale,
                status="killed",
                outcome="error",
                detail="The engine stopped while this step ran; the sprint runs it again.",
            )
        now = utc_now_text()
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
                facts=lambda event: facts_of_engine_event(place, run, event, step=step.id, visit=visit),
            )

        commit: str | None = None
        try:
            with WorktreeManager(project).check_tree(sprint.id) as (tree, commit):
                result = self._execute(project, step, tree, record)
            outcome, detail = result.outcome, result.detail
        except WorktreeError as exc:
            outcome = "blocked"
            detail = f"The tree to run {step.id!r} in could not be made: {exc}"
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
        return CheckEnd(outcome=outcome, detail=detail, run_id=run.id, commit=commit)

    def _execute(
        self,
        project: Project,
        step: WorkflowStep,
        tree: Path,
        record: Callable[[BuiltinEventRecord], None],
    ):
        if step.role == RUN_TESTS_ROLE:
            return self.executor._run_tests(
                project=project,
                working_dir=tree,
                step_id=step.id,
                event_recorder=record,
                interrupt_poll=self.interrupt_poll,
            )
        assert step.role == COMMAND_ROLE, step.role
        return self.executor._command(
            project=project,
            working_dir=tree,
            command=step.command,
            timeout_seconds=step.timeout_seconds,
            step_id=step.id,
            event_recorder=record,
            interrupt_poll=self.interrupt_poll,
        )


__all__ = ["CheckEnd", "SprintCheckRunner"]
