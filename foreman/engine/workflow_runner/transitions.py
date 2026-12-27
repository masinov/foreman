"""A step's end recorded, and the workflow followed to the next step.
"""

from __future__ import annotations

from collections.abc import Mapping

from ...definitions.roles import ladder_room_of
from ...definitions.workflows import WorkflowDefinition, WorkflowStep, WorkflowTransition
from ...domain.models import Project, Run, Task
from ...domain.hand_merge import ENDED_WITHOUT_MERGE_EVENT, MERGE_ROLE
from ...domain.outcome_facts import MERGE_FACTS, MERGE_LANDED, merge_records, refused_guard, run_records
from ...domain.plan_checks_before import PLAN_CHECKS_BEFORE
from ...domain.outcomes import DENY, ERROR, FAILURE, KILLED, STEER, SUCCESS
from ...domain.settings import ProjectSettings
from ...definitions.gate_steps import HUMAN_GATE_ROLE, STEP_LOST_EVENT, STEP_TIMED_OUT_EVENT
from ...domain.blocks import Block, resuming
from ..gates import blocked_reason_for_unhandled_outcome
from ..model_selection import resolve_step_model_selection
from ..step_failures import (
    NO_RESULT,
    REVIEW,
    TESTS,
    move_up_line,
    own_failure_type,
)
from ...domain.transitions import STEP, fact_ref, move_ref, move_task
from ...history.routes import RouteChoice, record_route_taken, resolve_route, route_record
from ...mutations import Mutations
from ..plan import plan_fields
from .base import WorkflowRunnerBase

STEP_FAILED_EVENT = "workflow.step_failed"
STEP_MOVES_UP_EVENT = "workflow.step_moves_up"

#: The event the merge step blocks a task with when its trees refuse the merge.
MERGE_BLOCKED_EVENT = "engine.merge_blocked"

#: Reasons of that event that say something about the work, not about the
#: trees: there is no branch, or nothing on it to merge. Unblocking such a task
#: starts it over, as a blocked task always did; running the merge again would
#: block again.
MERGE_BLOCKS_ABOUT_THE_WORK = frozenset({"missing_source", "missing_target", "same_branch", "no_delta"})


class Transitions(WorkflowRunnerBase):
    """Transitions between steps."""

    def _record_step_completed(
        self,
        run: Run,
        project: Project,
        task: Task,
        step_def: WorkflowStep,
        step: str,
        outcome: str,
        settings: ProjectSettings,
    ) -> None:
        """Record that a step finished, and what follows from it for the task."""

        self.records.emit_event(
            run,
            "workflow.step_completed",
            {"step": step, "outcome": outcome},
        )

        # Evidence built for the reviewer's prompt predates the review. Now
        # that a decision exists, record it, so the task shows what was
        # decided rather than "no review yet" until the merge step.
        if (
            task.completion_evidence is not None
            and not step_def.role.startswith("_builtin:")
            and step_def.role in self.roles
            and self.roles[step_def.role].completion.output.extract_decision
        ):
            task.completion_evidence = self.build_completion_evidence(
                task, project
            )
            self.tasks.save(task)

    def _failure_of_own_work(
        self,
        workflow: WorkflowDefinition,
        run: Run,
        step_def: WorkflowStep,
        step: str,
        outcome: str,
        project: Project | None = None,
        task: Task | None = None,
        *,
        route: tuple[WorkflowTransition | None, RouteChoice | None] | None = None,
    ) -> tuple[str, str] | None:
        """The step whose own work failed with this end, and how: ``(step, kind)``.

        Only three ends are a failure of a step's own work (ADR-0041): its run
        ended without a result, the review sent its work back, the tests
        failed after it. A review or the tests fail the step the workflow
        sends the work back to. Everything else is not counted: a restart or a
        Stop never gets here, and a conflict send-back, a failed merge, a
        usage wait, an infrastructure error and a person's send-back are
        not the work's fault.
        """

        builtin = step_def.role.startswith("_builtin:")
        if not builtin:
            role = self.roles.get(step_def.role)
            if role is None:
                return None
            # A run a limit stopped (cost, time) is the project's limit, not the work.
            stopped_by_limit = run.status in ("killed", "timeout")
            if outcome in (ERROR, KILLED) and not stopped_by_limit and own_failure_type(run.failure_type):
                return step, NO_RESULT
            if role.completion.output.extract_decision and outcome in (DENY, STEER):
                target = self._agent_step_sent_back_to(workflow, step, outcome, project, task, route=route)
                return (target, REVIEW) if target else None
            return None
        if step_def.role == "_builtin:run_tests" and outcome == FAILURE:
            # No test command is a setup problem, not failing tests.
            ran = any(
                event.event_type == "engine.test_run" and event.payload.get("command")
                for event in self.store.list_events(run_id=run.id)
            )
            target = self._agent_step_sent_back_to(workflow, step, outcome, project, task, route=route)
            if not (ran and target) or self._after_branch_update(run):
                return None
            return target, TESTS
        return None

    def _stopped_by_time_limit_without_changes(self, run: Run, step_def: WorkflowStep | None) -> bool:
        """Whether the time limit stopped an agent step whose role writes nothing to the branch."""

        if step_def is None or step_def.role.startswith("_builtin:") or run.status != "timeout":
            return False
        role = self.roles.get(step_def.role)
        return role is not None and role.write_scope == "none"

    def _lost_to_infrastructure(self, run: Run) -> bool:
        """Whether a step ended for a reason that was not its work.

        An agent's run the infrastructure failed (its worker was lost, the
        backend's process or transport failed after every retry), a test
        step that could not run the tests at all (its run's own outcome is
        ``blocked``; the route sees it as an error), or a merge its trees
        refused (``engine.merge_blocked``: a task worktree with uncommitted
        changes, an integration worktree that is not clean, no worktree to
        update the branch in, an integration worktree that cannot be made, or
        decision numbers that clash). The work was tested, reviewed and
        approved, and none of that is done again (FOR-F3). A merge the
        completion guard refused is a judgement of the work, and still starts
        over; so does one refused because the branch is gone or has nothing to
        merge (``MERGE_BLOCKS_ABOUT_THE_WORK``).
        """

        if run.role_id in ("_builtin:run_tests", "_builtin:command"):
            return run.outcome == "blocked"
        if run.role_id == "_builtin:merge":
            return run.outcome == "blocked" and any(
                event.event_type == MERGE_BLOCKED_EVENT
                and event.payload.get("reason") not in MERGE_BLOCKS_ABOUT_THE_WORK
                for event in self.store.list_events(run_id=run.id)
            )
        return not run.role_id.startswith("_builtin:") and run.failure_type == "infrastructure"

    def _after_branch_update(self, run: Run) -> bool:
        """Whether this run came right after the branch was brought up to date.

        Either the merge step updated the branch and sent the task back to
        tests, or the test step itself merged the default branch in before
        running tests. Tests that fail then may fail on the default branch's
        new commits, not on the step's work: a send-back after an update is
        not counted.
        """

        if any(
            event.event_type == "engine.branch_sync"
            for event in self.store.list_events(run_id=run.id)
        ):
            return True
        earlier = [
            each
            for each in self.store.list_runs(task_id=run.task_id)
            if each.id != run.id and (each.started_at or "") <= (run.started_at or "")
        ]
        steps = [each for each in earlier if each.role_id != "_builtin:orchestrator"]
        return bool(steps) and steps[-1].role_id == "_builtin:merge"

    def _agent_step_sent_back_to(
        self,
        workflow: WorkflowDefinition,
        step: str,
        outcome: str,
        project: Project | None = None,
        task: Task | None = None,
        *,
        route: tuple[WorkflowTransition | None, RouteChoice | None] | None = None,
    ) -> str | None:
        """The agent step an end sends the work back to, or None.

        The step the task really goes to: where routes depend on facts, the
        one they choose for this task, not the first (sprint 69 review: a
        deny routed on ``visits:`` charged no step, or the wrong one).
        ``route`` is the route already chosen for this end, when it was: it
        is not read again (sprint 70 final review).
        """

        if route is not None:
            transition = route[0]
        elif project is not None and task is not None:
            transition, _ = resolve_route(workflow, project, task, step, f"completion:{outcome}", store=self.store)
        else:
            transition = workflow.find_transition(step, outcome)
        target = workflow.get_step(transition.to_step) if transition and transition.to_step else None
        if target is None or target.role.startswith("_builtin:") or target.role not in self.roles:
            return None
        return target.id

    def _charge_failure(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        run: Run,
        step_def: WorkflowStep,
        step: str,
        outcome: str,
        *,
        route: tuple[WorkflowTransition | None, RouteChoice | None] | None = None,
    ) -> str | None:
        """Count a failure of a step's own work, and move the step up when due.

        Returns the step charged, or None when this end is not a failure of
        a step's own work. The count is per step and model, kept on the task.
        A move up is a line in the task's Activity with its reason.
        """

        failed = self._failure_of_own_work(
            workflow, run, step_def, step, outcome, project, task, route=route
        )
        if failed is None:
            return None
        target, kind = failed
        target_def = workflow.get_step(target)
        role = self.roles.get(target_def.role) if target_def is not None else None
        if role is None:
            return None
        before = resolve_step_model_selection(
            task=task, role=role, project=project, step_id=target
        )
        model = run.model if target == step else self._latest_model(task, target)
        model = model or before.model or ""
        counts = {name: dict(models) for name, models in task.step_failures.items()}
        on_model = counts.setdefault(target, {})
        on_model[model] = int(on_model.get(model, 0)) + 1
        task.step_failures = counts
        self.tasks.save(task)
        self.records.emit_event(
            run,
            STEP_FAILED_EVENT,
            {"step": target, "role_id": role.id, "model": model, "kind": kind, "count": on_model[model]},
        )
        after = resolve_step_model_selection(
            task=task, role=role, project=project, step_id=target
        )
        if after.moves_up > before.moves_up and after.model:
            kinds = [
                event.payload.get("kind", "")
                for event in self.store.list_events(task_id=task.id)
                if event.event_type == STEP_FAILED_EVENT
                and event.payload.get("step") == target
                and event.payload.get("model") == model
            ][-on_model[model]:]
            line = move_up_line(target, after.model, kinds)
            moved = self.records.create_system_run(
                task, workflow_step=target, outcome="success", detail=line
            )
            self.records.emit_event(
                moved,
                STEP_MOVES_UP_EVENT,
                {
                    "step": target,
                    "role_id": role.id,
                    "from_model": model,
                    "to_model": after.model,
                    "failures": on_model[model],
                    "escalate_after": role.agent.escalate_after,
                    "reason": line,
                },
            )
        return target

    def _tell_of_block(self, run: Run, task: Task) -> None:
        """Raise the attention turn of a task the workflow left blocked.

        A step whose outcome no transition handles is the most common block
        (a step that failed at its work, a review that could not be read),
        and it is the engine's: a person is told, with the reason. A block
        this run already raised a turn for (a built-in step that blocked the
        task, a blocker signal) is not told twice.
        """

        self.records.emit_attention_needed(
            run,
            task.id,
            self.records.attention_trigger_for_block(task),
            reason=task.blocked_reason,
        )

    def _latest_model(self, task: Task, step: str) -> str | None:
        """The model the step's latest agent run used."""

        for run in reversed(self.store.list_runs(task_id=task.id)):
            if run.workflow_step == step and not run.role_id.startswith("_builtin:") and run.model:
                return run.model
        return None

    def _rested_on(
        self, workflow: WorkflowDefinition, task: Task, run: Run, step: str, outcome: str
    ) -> tuple[Mapping[str, str], ...]:
        """The records of the ledger ``run``'s outcome was read from (``domain/outcome_facts.py``).

        They are written already, each with the record of what it records
        (``step_facts.py``), before the move that names them.
        """

        step_def = workflow.get_step(step)
        role = step_def.role if step_def is not None else run.role_id
        if role == HUMAN_GATE_ROLE:
            # Only a setting's answer comes here, and the move names the setting.
            return ()
        facts = self.store.facts(task.id, run_id=run.id)
        if role == MERGE_ROLE:
            if outcome == SUCCESS or any(fact.name == MERGE_LANDED for fact in facts):
                return merge_records(
                    self.store.facts(task.id, names=MERGE_FACTS),
                    self.store.transitions(task.id),
                    workflow.merge_gates(step),
                )
            return refused_guard(facts)
        if role == "_builtin:mark_done":
            return self._end_rested_on(workflow, task, run) if outcome == SUCCESS else refused_guard(facts)
        if plan_fields(run.record) is not None:
            # A plan goes on when its checks were run before the work, on the engine's own run.
            facts = [
                *facts,
                *(
                    fact
                    for fact in self.store.facts(task.id, names=(PLAN_CHECKS_BEFORE,))
                    if fact.value.get("plan_run_id") == run.id
                ),
            ]
        return run_records(facts, outcome)

    def _end_rested_on(
        self, workflow: WorkflowDefinition, task: Task, run: Run
    ) -> tuple[Mapping[str, str], ...]:
        """What a task's end rested on: its merge, or the person's move that passed the merge over."""

        for event in self.store.list_events(run_id=run.id):
            if event.event_type == ENDED_WITHOUT_MERGE_EVENT:
                passed = event.payload.get("merge_passed_over") or {}
                return (move_ref(passed["transition_id"]),) if passed.get("transition_id") else ()
        if not workflow.has_merge_step:
            return ()
        return tuple(fact_ref(fact.id) for fact in self.store.facts(task.id, names=(MERGE_LANDED,))[-1:])

    def _follow_transition(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        run: Run,
        *,
        step: str,
        outcome: str,
        detail: str,
        failed_step: str | None = None,
        route: tuple[WorkflowTransition | None, RouteChoice | None] | None = None,
        made_by: str = STEP,
        actor: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Move the task along its workflow. Returns the next step and what it carries.

        The next step is None when the workflow ends here: the task is done,
        or no transition handles the outcome and the task is blocked. A step
        whose own run failed, and that its role gives more than one model, is
        run again when the workflow says nothing of its failure: the models
        it has are what the failure is answered with (ADR-0041).

        ``route`` is the route the caller already chose for this end, under
        its guard for a git error: it is taken as it is, never read a second
        time, so a failure on a second reading cannot leave the finished step
        as the task's step (sprint 70 final review).

        Every move is a transition (``domain/transitions.py``): made by the
        step's own outcome, or by ``made_by`` with ``actor`` (a gate a
        setting answered: ``policy``, ``merge_approval=auto``).
        """

        rested_on = self._rested_on(workflow, task, run, step, outcome)

        def move(to_step: str | None, *, again: bool = False, choice: RouteChoice | None = None) -> None:
            move_task(
                task,
                to_step,
                made_by=made_by,
                outcome=outcome,
                actor=actor,
                # A run that recorded no commit (a step with no worktree)
                # names what the task is at, as every move does.
                subject=run.commit_sha or self._task_head(project, task),
                run_id=run.id,
                route=route_record(choice),
                again=again,
                rested_on=rested_on,
            )

        # Where the routes depend on facts, the first whose facts all hold.
        trigger = f"completion:{outcome}"
        if route is None:
            route = resolve_route(workflow, project, task, step, trigger, store=self.store)
        transition, choice = route
        if transition is None and failed_step == step and self._has_models_to_move_up(task, step, workflow):
            self.records.emit_event(
                run, "workflow.step_retried", {"step": step, "outcome": outcome}
            )
            # What the step was given (the review's findings) stays; why the
            # last attempt ended is added to it.
            given = task.workflow_carried_output
            carried = (
                f"{given}\n\nThe previous attempt at this step ended without a result: {detail}"
                if given and given != detail
                else detail
            )
            # The step runs again, with its next model: a move to itself.
            move(step, again=True)
            task.workflow_carried_output = carried
            self.tasks.save(task)
            return step, carried
        if transition is None:
            if task.status != "done":
                self.records.emit_event(
                    run,
                    "workflow.no_transition",
                    {"step": step, "outcome": outcome},
                )
                task.status = "blocked"
                task.blocked_reason = blocked_reason_for_unhandled_outcome(
                    workflow=workflow,
                    step=step,
                    outcome=outcome,
                    detail=detail,
                )
                # No route for this end: the workflow starts over on Unblock,
                # unless one of the two below keeps the step.
                task.block = Block(kind="no_route", step=step)
                if self._stopped_by_time_limit_without_changes(run, workflow.get_step(step)):
                    # A review the time limit stopped changed nothing on the
                    # branch: the task stays at the step, and Unblock runs it
                    # again instead of starting the workflow over (FOR-134).
                    # No automatic rerun: the person sees the block first.
                    task.block = resuming("step_timed_out", step)
                    self.records.emit_event(
                        run,
                        STEP_TIMED_OUT_EVENT,
                        {"step": step, "reason": task.blocked_reason},
                    )
                    self.tasks.save(task)
                    self.leases.release(task, project)
                    self._tell_of_block(run, task)
                    return None, None
                if self._lost_to_infrastructure(run):
                    # The step did not fail at its work: its worker was lost,
                    # or the tests could not be run. The task stays at the
                    # step, and Unblock runs it again; nothing before it is
                    # repeated.
                    task.block = resuming("step_lost", step)
                    self.records.emit_event(
                        run,
                        STEP_LOST_EVENT,
                        {"step": step, "reason": task.blocked_reason},
                    )
                    self.tasks.save(task)
                    self.leases.release(task, project)
                    self._tell_of_block(run, task)
                    return None, None
            # The end of the workflow (the task is done), or a block that
            # starts it over on Unblock.
            move(None)
            task.workflow_carried_output = None
            # The notes its findings carried end in the write that makes the
            # task done: an engine that stops leaves both or neither (FOR-F222).
            mutations = Mutations(self.store, via="engine", actor="engine", role="engine")
            self.tasks.save(
                task,
                also=(
                    (lambda: mutations.end_notes_for_closed_task(project, task))
                    if task.status == "done" and task.task_key
                    else None
                ),
            )
            self.leases.release(task, project)
            if task.status == "blocked":
                self._tell_of_block(run, task)
            return None, None

        if choice is not None:
            record_route_taken(self.records, task, step, choice)
        self.records.emit_event(
            run,
            "workflow.transition",
            {
                "from_step": step,
                "to_step": transition.to_step,
                "trigger": transition.trigger,
            },
        )
        carried_output = detail if transition.carry_output else None
        if transition.trigger == "completion:conflict":
            task.step_visit_counts = {}
            self.records.emit_event(
                run,
                "workflow.step_visit_reset",
                {
                    "reason": "merge_conflict_recovery",
                    "from_step": step,
                    "to_step": transition.to_step,
                },
            )
        # The next step is recorded in the same write that leaves this one. A
        # crash before that step starts then resumes there; with the step
        # cleared first, recovery restarted the whole task and an approval
        # recorded a moment earlier was lost.
        move(transition.to_step, again=True, choice=choice)
        task.workflow_carried_output = carried_output if transition.to_step is not None else None
        self.tasks.save(task)
        return transition.to_step, carried_output

    def _ladder_visits(self, task: Task, step: str, workflow: WorkflowDefinition) -> int:
        """The visits a step's models may take with their failures; 0 without a ladder."""

        if not self._has_models_to_move_up(task, step, workflow):
            return 0
        step_def = workflow.get_step(step)
        role = self.roles.get(step_def.role) if step_def is not None else None
        if role is None:
            return 0
        # One reckoning with the workflow's validation of `visits:` facts.
        return ladder_room_of({step_def.role: role}).get(step_def.role, 0)

    def _has_models_to_move_up(self, task: Task, step: str, workflow: WorkflowDefinition) -> bool:
        step_def = workflow.get_step(step)
        role = self.roles.get(step_def.role) if step_def is not None else None
        if role is None:
            return False
        pinned = (task.executor_overrides or {}).get("models")
        if isinstance(pinned, dict) and pinned.get(step):
            return False
        return len(role.agent.model_ladder) > 1
