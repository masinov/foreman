"""A human gate and a built-in step, and the events they leave.
"""

from __future__ import annotations

import time
from typing import Callable

from ..review_findings import ReviewFindings
from ...definitions.gate_steps import HUMAN_GATE_ROLE, steps_into
from ...definitions.workflows import RUN_TESTS_ROLE, WorkflowDefinition, WorkflowStep
from ...domain.errors import EngineCommandInterrupt
from ...domain.models import HumanGateDecision, Project, Run, Task, utc_now_text
from ...domain.transitions import commit_of
from ...domain.outcomes import (
    APPROVE,
    BLOCKED,
    CONFLICT,
    ERROR,
    normalize_agent_outcome,
)
from ...domain.policy import PolicyMatrix, describe_resolution
from ...history.records import new_id
from ...repo.git import GitError, head_sha
from ...mutations.gates import current_gate_version
from ..branch_sync import task_working_dir
from ..builtins.base import BuiltinEventRecord, BuiltinResult
from ..builtins.done import WORKTREE_REMOVE_FAILED_EVENT
from ...domain.hand_merge import MERGE_EVENT, MERGE_ROLE
from ..step_facts import COMMAND_RESULT_FACTS, earlier_tests_of, facts_of_engine_event, facts_of_guard
from ..document_changes import note_document_changes
from ..gates import gate_policy_decision
from ..recovery import record_worktree_removal
from ..unstable_tests import UnstableTests
from ...history.logs import get_logger
from ...runner import process
from .base import WorkflowRunnerBase

_LOGGER = get_logger("orchestrator")


class BuiltinSteps(WorkflowRunnerBase):
    """Human gates and built-in steps."""

    def _run_human_gate_step(
        self,
        project: Project,
        task: Task,
        step_def: WorkflowStep,
        *,
        step: str,
        visit_count: int,
        carried_output: str | None,
        workflow: WorkflowDefinition | None = None,
    ) -> tuple[Run, str, str] | None:
        """Run a human-gate step. Returns None when the task now waits for a person.

        Policy may decide the gate on its own (``auto``), in which case the
        step has an outcome like any other.
        """

        run = self.records.create_running_run(
            task,
            role_id=step_def.role,
            workflow_step=step,
            agent_backend="builtin",
        )
        self.records.emit_event(
            run,
            "workflow.step_started",
            {"step": step, "visit_count": visit_count, "visit": task.visit_number(step)},
        )
        self._emit_policy_resolved(run, project, task)
        gate_policy = gate_policy_decision(project, task, step_def)
        if gate_policy == "auto":
            outcome, detail = self._auto_approve_gate(
                run, project, task, step_def, workflow=workflow
            )
        else:
            result = self.builtin_executor.execute(
                step_def.role,
                project=project,
                task=task,
                step_id=step,
                carried_output=carried_output,
                store=self.store,
                event_recorder=lambda event_record: self.persist_builtin_event(run, event_record),
                working_dir=task_working_dir(project, task),
            )
            # The pause is written with the task's wait at the gate, in one
            # transaction: an engine that stops between the two left a task
            # waiting for a person nobody was told of, which recovery, finding
            # it blocked, never told them either.
            task.pending_events.append(
                self.records.run_event(
                    run,
                    "workflow.paused",
                    {
                        "step": step,
                        "reason": "human_gate",
                        "policy": step_def.policy,
                        # What the project asked to be told about; the
                        # delivery worker acts on this persisted decision.
                        "notify": self.records.notification_policy(project, task),
                    },
                )
            )
            self.tasks.save(task)
            self.records.complete_run(
                run,
                status="completed",
                outcome=result.outcome,
                detail=result.detail,
            )
            self.emit_builtin_events(run, result.events)
            # A task waiting for a person is not being worked on. Left
            # held, the lease made the engine wait out its remaining
            # lifetime before it could act on the decision.
            self.leases.release(task, project)
            return None
        return run, outcome, detail

    def _run_builtin_step(
        self,
        project: Project,
        task: Task,
        step_def: WorkflowStep,
        *,
        step: str,
        visit_count: int,
        carried_output: str | None,
        workflow: WorkflowDefinition | None = None,
    ) -> tuple[Run, str, str]:
        """Run a built-in step (tests, merge, mark done) and record its run."""

        run = self.records.create_running_run(
            task,
            role_id=step_def.role,
            workflow_step=step,
            agent_backend="builtin",
        )
        self.records.emit_event(
            run,
            "workflow.step_started",
            {"step": step, "visit_count": visit_count, "visit": task.visit_number(step)},
        )
        self._emit_policy_resolved(run, project, task)
        builtin_started = time.monotonic()
        try:
            result = self.builtin_executor.execute(
                step_def.role,
                project=project,
                task=task,
                step_id=step,
                carried_output=carried_output,
                store=self.store,
                # What a command step names in its workflow.
                command=step_def.command,
                timeout_seconds=step_def.timeout_seconds,
                # Saved as they happen, so each record carries its own time:
                # the tests' start is when they started, and their output can
                # be followed while they run.
                event_recorder=lambda event_record: self.persist_builtin_event(
                    run, event_record, task=task, visit=task.visit_number(step)
                ),
                evidence_builder=self.build_completion_evidence,
                working_dir=task_working_dir(project, task),
                # A merge lands the commit its gate approved, not the branch's
                # head at the moment git runs.
                merge_commit=(
                    approved[1]
                    if workflow is not None
                    and (approved := self._approved_commit(workflow, task, step_def))
                    else None
                ),
                # The declared merge requirements of this step (or the workflow's
                # merge step for mark_done), ADR-0053 decision 3.
                requires=(
                    step_def.requires
                    if step_def.requires is not None
                    else (workflow.merge_requires if workflow is not None else None)
                ),
                # The gates whose approval is this merge's; any merge's for
                # mark_done.
                merge_gates=(
                    workflow.merge_gates(step if step_def.role == MERGE_ROLE else None)
                    if workflow is not None
                    else None
                ),
                # Whether the task ends through a merge: a workflow without a
                # merge step ends its tasks without one (ADR-0053 decision 4).
                merges=workflow.has_merge_step if workflow is not None else None,
                # Whether a conflict here has somewhere to go: the test step
                # of a workflow that routes none runs the tests (FOR-F235).
                routes_conflict=(
                    workflow is None or workflow.find_transition(step_def.id, CONFLICT) is not None
                ),
                # A user's Stop, or an engine command, may cut a test run.
                interrupt_poll=lambda: self._poll_commands(task.id),
            )
        except EngineCommandInterrupt as exc:
            # Settled as an agent step is (``execute_guarded``): killed, the
            # task resumable at this step, and the interrupt goes on up.
            self.records.emit_event(
                run, "agent.killed", {"reason": str(exc), "gate_type": "command"}
            )
            self.records.complete_run(
                run,
                status="killed",
                outcome=ERROR,
                detail=str(exc),
                duration_ms=int((time.monotonic() - builtin_started) * 1000),
            )
            self.leases.release(task, project)
            raise
        # In a place, a shutdown signal ends the step's command from another
        # thread: a test run it killed did not fail (ADR-0051). The run is
        # left for recovery, as a shutdown in the main thread leaves it.
        process.raise_if_shutting_down()
        # The task is not saved here: what the step set on it (done, or
        # blocked) is written with the step's move, in one transaction
        # (ADR-0053 decision 2). Saved first, an error before the move left a
        # finished task with no closing transition, which recovery never
        # wrote. Unsaved, the task is still at this step and runs it again.
        self.records.complete_run(
            run,
            status="completed",
            outcome=result.outcome,
            detail=result.detail,
            # A test run or a merge takes real time; recording 0 made
            # every built-in step look instantaneous.
            duration_ms=int((time.monotonic() - builtin_started) * 1000),
            # What the step's move and facts are about (ADR-0053 decision 3).
            commit_sha=commit_of(self._builtin_subject(project, task, run, result.events)),
            facts=(
                None
                if result.guard_result is None
                else lambda done_run: facts_of_guard(
                    task, done_run, result.guard_result, step=step, visit=task.visit_number(step)
                )
            ),
        )
        # A merge's fact is written with its ``engine.merge`` event, so a merge
        # that landed is in the ledger even if the engine stops before the
        # step's move (FOR-F119).
        self.emit_builtin_events(run, result.events, task=task, visit=task.visit_number(step))
        # What announces the task's closing write, and what follows it, wait
        # for it (``_closing_work``); kept with the run they are of, so a block
        # written before the move never carries them.
        if result.closing_events or result.after_close is not None:
            self._closing[task.id] = (run.id, result)
        else:
            self._closing.pop(task.id, None)
        if step_def.role == RUN_TESTS_ROLE and result.outcome == "success":
            # The pass is real and the task goes on; the tests it shows to be
            # unstable are reported apart.
            UnstableTests(self.store, self.records).report(
                project, run, owner_id=task.id, task=task
            )
        if step_def.role == "_builtin:merge" and result.outcome == "success":
            self._note_document_changes(project, task)
            # The merge is done whatever happens here: a failure is recorded
            # and shown, and never fails the step (ADR-0045 section 2).
            ReviewFindings(self.store, self.records).collect(project, task.task_key)
        # A builtin that blocks (e.g. the merge/mark_done completion
        # guard rejecting weak evidence) sets the task to blocked itself
        # and never routes through ``_create_system_run``; raise the one
        # attention-needed turn here so supervision still fires.
        if result.outcome == BLOCKED:
            self.records.emit_attention_needed(
                run,
                task.id,
                self.records.attention_trigger_for_block(task),
                reason=task.blocked_reason or result.detail,
            )
        outcome = normalize_agent_outcome(result.outcome)
        detail = result.detail
        return run, outcome, detail

    def _closing_work(self, run: Run, task: Task) -> Callable[[], tuple[BuiltinEventRecord, ...]] | None:
        """Queue what ``run``'s step announces on the task's closing write; return what follows it.

        A built-in step changes nothing outside the database before the task's
        closing write (its status and the move out of the step): its
        ``closing_events`` (``task.completed``) are written in that
        transaction (``Task.pending_events``), so a task cancelled meanwhile
        is not announced and a step run again after an error announces once;
        its ``after_close`` (the worktree removed) is returned for
        :meth:`_after_closing_write`. None when the step left neither.
        """

        kept = self._closing.pop(task.id, None)
        if kept is None or kept[0] != run.id:
            return None
        result: BuiltinResult = kept[1]
        for record in result.closing_events:
            payload = {**record.payload, "schema_version": record.schema_version}
            task.pending_events.append(self.records.run_event(run, record.event_type, payload))
        return result.after_close

    def _after_closing_write(
        self,
        run: Run,
        task: Task,
        after_close: Callable[[], tuple[BuiltinEventRecord, ...]] | None,
    ) -> None:
        """Do what a step left for after its closing write, and record it on the step's run.

        The task's status is written: this follows it and never changes it,
        and an error here is never the task's. One in the work itself is
        recorded, with the worktree it may have left. One in the write that
        records a removal is logged, and the task still names a tree that is
        gone: ``Recovery.finish_done_tasks`` finishes that at the engine's next
        start, as it does for an engine that stopped anywhere in here (FOR-F153).
        """

        if after_close is None:
            return
        recorded = task.worktree_path
        try:
            events = after_close()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("What follows the closing write of task %s failed", task.id)
            events = (
                BuiltinEventRecord(
                    event_type=WORKTREE_REMOVE_FAILED_EVENT,
                    payload={"path": recorded, "error": f"{type(exc).__name__}: {exc}"},
                ),
            )
        try:
            record_worktree_removal(self.store, self.records, run, task, recorded, events)
        except Exception:  # noqa: BLE001
            _LOGGER.exception(
                "Could not record what followed the closing write of task %s; "
                "the engine's next start finishes it",
                task.id,
            )

    def _builtin_subject(
        self, project: Project, task: Task, run: Run, events: tuple[BuiltinEventRecord, ...]
    ) -> str:
        """The commit a built-in step is about: the task branch's commit it tested or merged.

        Read from the step's own events where they name it (the head the
        tests ran on, the branch head a merge landed), else the commit the
        task is at now (``_task_head``): the same commit an agent's run
        records as the head it ended on, so a reader of the ledger matches
        every move to the branch head alike.
        """

        recorded = [*self.store.list_events(run_id=run.id), *events]
        for event in reversed(recorded):
            payload = event.payload or {}
            if event.event_type == MERGE_EVENT and payload.get("branch_head"):
                return str(payload["branch_head"])
            if event.event_type in COMMAND_RESULT_FACTS and payload.get("head_sha"):
                return str(payload["head_sha"])
        return self._task_head(project, task)

    def _note_document_changes(self, project: Project, task: Task) -> None:
        """Tell the unfinished tasks that rest on a document this merge changed.

        Read from the merge's record, not from what this run of the step did:
        a step finished from the record of a merge an earlier engine landed
        tells the same tasks, each once (FOR-F165). The merge is done whatever
        happens here, so a failure is logged and does not fail the step. A task
        whose work another task's merge carried tells nobody: that merge told
        them when it landed.
        """

        merges = [event for event in self.store.list_events(task_id=task.id) if event.event_type == MERGE_EVENT]
        merge = merges[-1] if merges else None
        if merge is None or merge.payload.get("carried_by"):
            return
        try:
            note_document_changes(
                self.records,
                self.store,
                project,
                task,
                from_sha=merge.payload.get("target_before"),
                sha=merge.payload.get("sha"),
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not note the documents the merge of %s changed", task.id)

    def _emit_policy_resolved(self, run: Run, project: Project, task: Task) -> None:
        """Record the resolved policy matrix once, on the task's first step.

        The audit trail should answer why a person was (or was not) asked, not
        only that they were, so every decision is written with the layer that
        produced it. Written once per task: resuming a paused task does not
        re-resolve anything a reader has not already seen.
        """

        if self.store.has_event(task_id=task.id, event_type="policy.resolved"):
            return
        resolved = PolicyMatrix.for_project(project).resolve_task(task)
        self.records.emit_event(
            run,
            "policy.resolved",
            {
                "task_type": task.task_type,
                "decisions": describe_resolution(resolved),
            },
        )

    def _moved_since_approval(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        step_def: WorkflowStep,
    ) -> tuple[str, str, str] | None:
        """A merge step whose branch moved after the gate before it approved it.

        What lands must be what was approved: the merge-approval decision
        that leads to this step recorded the branch's head. Returns the gate
        step, the approved commit and the branch's head now when they differ;
        None when nothing was recorded or the branch is where it was approved.
        """

        approved = self._approved_commit(workflow, task, step_def)
        if approved is None:
            return None
        gate_step, approved_sha = approved
        try:
            head = head_sha(project.repo_path, f"refs/heads/{task.branch_name}")
        except (GitError, OSError):
            return None  # the merge itself says what is wrong with the branch
        if not head or head == approved_sha:
            return None
        return gate_step, approved_sha, head

    def _approved_commit(
        self,
        workflow: WorkflowDefinition,
        task: Task,
        step_def: WorkflowStep,
    ) -> tuple[str, str] | None:
        """The gate step and the commit a merge step's approval recorded, if any."""

        if step_def.role != "_builtin:merge" or not task.branch_name:
            return None
        gates = [
            transition.from_step
            for transition in workflow.transitions
            if transition.to_step == step_def.id
            and transition.trigger == "completion:approve"
            and (gate := workflow.get_step(transition.from_step)) is not None
            and gate.role == HUMAN_GATE_ROLE
        ]
        decisions = [
            decision
            for gate_step in gates
            if (decision := self.store.get_human_gate_decision(task.id, gate_step)) is not None
        ]
        if not decisions:
            return None
        decision = max(decisions, key=lambda found: found.decided_at)
        if decision.decision != "approve" or not decision.branch_sha:
            return None
        return decision.workflow_step, decision.branch_sha

    def _auto_approve_gate(
        self,
        run: Run,
        project: Project,
        task: Task,
        step: WorkflowStep,
        *,
        workflow: WorkflowDefinition | None = None,
    ) -> tuple[str, str]:
        """Approve a policy-governed gate on the engine's behalf, with an audit record.

        The decision is recorded against the version at the gate, as a
        person's is: the commits of a merge, the plan and its run.
        """

        detail = f"Auto-approved by policy ({step.policy}=auto)."
        version = current_gate_version(
            self.store,
            project,
            task,
            step.policy,
            plan_steps=steps_into(workflow, step.id) if workflow is not None else None,
        )
        payload: dict[str, object] = {"step": step.id, "policy": step.policy}
        if version.kind:
            payload["version"] = {**version.to_dict(), "named": False}
        self.records.emit_event(run, "workflow.gate_auto_approved", payload)
        self.records.complete_run(
            run,
            status="completed",
            outcome=APPROVE,
            detail=detail,
            commit_sha=version.branch_sha,
        )
        self.store.save_human_gate_decision(
            HumanGateDecision(
                id=new_id("hg"),
                task_id=task.id,
                project_id=project.id,
                workflow_step=step.id,
                decision="approve",
                note=detail,
                decided_by=f"policy:{step.policy}",
                decided_at=utc_now_text(),
                run_id=run.id,
                branch_sha=version.branch_sha,
                base_sha=version.base_sha,
                plan_fingerprint=version.fingerprint,
                plan_run_id=version.plan_run_id,
            )
        )
        return (APPROVE, detail)

    def emit_builtin_events(
        self,
        run: Run,
        events: tuple[BuiltinEventRecord, ...],
        *,
        task: Task | None = None,
        visit: int | None = None,
    ) -> None:
        """Persist a built-in step's events and their facts, all or none.

        One transaction: a merge is never on record without what the step did
        with it (the push, the checkout brought along). An engine that stops
        first leaves none, and the merge is recorded whole when the step is
        finished from git (``merge_already_landed``).
        """

        self.records.emit_events(
            run,
            [
                (record.event_type, {**record.payload, "schema_version": record.schema_version})
                for record in events
            ],
            facts=(
                None
                if task is None
                else lambda event: facts_of_engine_event(
                    task,
                    run,
                    event,
                    step=run.workflow_step or "",
                    visit=visit,
                    earlier_tests=earlier_tests_of(self.store, task),
                )
            ),
        )

    def persist_builtin_event(
        self,
        run: Run,
        event_record: BuiltinEventRecord,
        *,
        task: Task | None = None,
        visit: int | None = None,
    ) -> None:
        """Persist one builtin event, with the fact it records when ``task`` is given.

        The tests' result and a merge are facts the engine ran (ADR-0053
        decision 3): written in the transaction that saves their event
        (``step_facts.facts_of_engine_event``), never later.
        """

        self.emit_builtin_events(run, (event_record,), task=task, visit=visit)
