"""The step loop and what it reads and writes between steps.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from ...definitions.roles import RoleDefinition
from ...definitions.gate_steps import ROUTE_UNREADABLE_EVENT, engine_block
from ...definitions.task_workflow import TASK, task_workflow
from ...definitions.workflows import WorkflowDefinition, WorkflowLoadError, WorkflowStep
from ...domain.blocks import ENGINE_SCOPE_SETTER, PROJECT_SCOPED_KINDS, Block
from ...domain.errors import EngineCommandInterrupt
from ...domain.models import CompletionEvidence, Project, Run, Task, utc_now_text
from ...domain.outcome_facts import GATE_DECISION, approval_records
from ...domain.plan_checks_before import sent_back
from ...domain.outcomes import (
    ASK,
    ERROR,
)
from ...domain.transitions import POLICY, STEP, move_task
from ...history.routes import record_route_taken, resolve_route, route_record
from ...history.subjects import move_subject
from ...definitions.question import (
    ANSWER_ROLE,
    ASKED_EVENT,
    ASKS_EXCEEDED_EVENT,
    MAX_ASKS_IN_A_ROW,
    QUESTION_BLOCKED_REASON,
    asks_exceeded_reason,
    question_of,
)
from ...history.records import RunRecords
from ...repo.context import ProjectContextProjection, relative_project_path
from ...repo.git import (
    GitError,
    head_sha,
    task_commits_on_default_branch,
    uncommitted_snapshot,
)
from ...runner.process import EngineShutdown
from ...store import ForemanStore
from ..agent_step import AgentStepRunner
from ..branch_sync import prepare_task_branch_for_step
from ...domain.errors import FencedWriteError
from ..builtins import BuiltinExecutor
from ..day_limit import DayLimit
from ..errors import (
    LeaseLostError,
    OrchestratorError,
    QuotaPauseError,
    TaskCancelledError,
)
from ..evidence import EvidenceBuilder
from ...domain.given import GivenFile, files_written
from ..holds import hold_of
from ..leasing import TaskLeases
from ..limits import resolve_project_settings
from ..prompts import PromptBuilder
from ..results import AgentExecutionResult
from ..signals import SignalHandler
from ..step_failures import step_cap_reason
from ..step_resources import RESOURCE_REFUSED_EVENT, StepResources, StepResourcesError
from ..task_worktrees import TaskWorktrees
from ..task_writes import TaskWrites
from ...domain.frozen import FROZEN_ACCEPTED_BY_STEP_EVENT
from ...history.capped import STEP_CAP_EVENT, cap_words, records_plan, route_past_cap, touched_at_cap
from ...history.plans import applied_plan_run_ids
from ...history.frozen import needs_head, settle_frozen
from ...repo.frozen import accept_frozen
from ...history.step_start import account_for_step_start, record_account, with_reason
from ..plan import PLAN_EVENT, apply_plan, plan_decision, plan_fields, plan_problems
from ...history.write_scope import NO_WORKTREE_SCOPES, branch_head, check_write_scope, needs_check



#: The kind of the block each event the engine blocks a task with stands for,
#: when the caller names none (``domain/blocks.py``).
BLOCK_KIND_OF_EVENT: dict[str, str] = {
    "workflow.loop_limit": "project_limit",
    "gate.cost_exceeded": "project_limit",
    "gate.time_exceeded": "project_limit",
    "workflow.models_exhausted": "models_exhausted",
    STEP_CAP_EVENT: "step_cap",
    RESOURCE_REFUSED_EVENT: "resource_refused",
    "engine.write_scope_violation": "write_scope",
    "engine.branch_violation": "branch",
    "engine.plan_refused": "plan_refused",
    ASKS_EXCEEDED_EVENT: "asks_exceeded",
    ROUTE_UNREADABLE_EVENT: "route_unreadable",
    "engine.merge_blocked": "no_route",
}

class WorkflowRunnerBase:
    """The loop: a check, the step, the record, the transition."""

    def __init__(
        self,
        store: ForemanStore,
        *,
        roles: Mapping[str, RoleDefinition],
        workflows: Mapping[str, WorkflowDefinition],
        records: RunRecords,
        leases: TaskLeases,
        tasks: TaskWrites,
        task_worktrees: TaskWorktrees,
        prompts: PromptBuilder,
        agent_steps: AgentStepRunner,
        signals: SignalHandler,
        evidence: EvidenceBuilder,
        builtin_executor: BuiltinExecutor,
        poll_commands: Callable[[str], None],
        build_evidence: Callable[[Task, Project], CompletionEvidence | None],
        refresh_definitions: Callable[[str], bool] | None = None,
        day_limit: DayLimit | None = None,
    ) -> None:
        self.store = store
        #: What the project may spend in a day while the manager is in charge of it.
        self.day_limit = day_limit or DayLimit(store, records)
        self.roles = roles
        self.workflows = workflows
        self.records = records
        self.leases = leases
        self.tasks = tasks
        self.task_worktrees = task_worktrees
        self.prompts = prompts
        self.agent_steps = agent_steps
        self.signals = signals
        self.evidence = evidence
        self.builtin_executor = builtin_executor
        self._poll_commands = poll_commands
        #: Asked with the project's id before each step: puts in ``roles`` and
        #: ``workflows`` what a person changed, and says whether it did. None
        #: when the definitions never change.
        self._refresh_definitions = refresh_definitions
        #: The engine's entry point for building evidence (see ``PromptBuilder``).
        self.build_completion_evidence = build_evidence
        #: Set by a resident engine: asked with a backend (``codex``,
        #: ``claude_code``) before a step of that backend starts. False while
        #: that backend's usage window is spent: the task stops before the
        #: step, resumable there, while steps of other backends and built-in
        #: steps (tests, merge, done) still run (ADR-0051). None runs every step.
        self.backend_available: Callable[[str], bool] | None = None
        #: Takes a step's resources before it starts and gives them back
        #: when it ends (ADR-0051 decision 9).
        self.step_resources = StepResources(store, leases=leases, records=records)
        #: A built-in step's result whose announcement and clean-up wait for
        #: the task's closing write, by task, with the run it is of
        #: (``BuiltinSteps._closing_work``).
        self._closing: dict[str, tuple[str, Any]] = {}

    def pause_for_quota(
        self,
        project: Project,
        task: Task,
        run: Run,
        *,
        step: str,
        carried_output: str | None,
        result: AgentExecutionResult,
    ) -> None:
        """Park one task at its current step until the backend quota resets.

        The visit that hit the quota did no work, so it is not charged against
        the step-visit budget; the task keeps ``in_progress`` with its resume
        point persisted the way a human gate persists it, and its lease is
        released so the next pass (this engine or another) can resume it.
        """

        counts = dict(task.step_visit_counts)
        if counts.get(step, 0) > 0:
            counts[step] -= 1
        task.step_visit_counts = counts
        task.status = "in_progress"
        task.blocked_reason = None
        move_task(task, step, made_by=STEP, outcome="quota_exhausted", run_id=run.id)
        task.workflow_carried_output = carried_output
        self.tasks.save(task)
        self.records.emit_event(
            run,
            "engine.quota_exhausted",
            {
                "step": step,
                "role_id": run.role_id,
                "backend": run.agent_backend,
                "retry_after": result.retry_after,
                "error": result.detail,
            },
        )
        self.leases.release(task, project)

    def _asks_in_a_row(self, task: Task, step: str) -> int:
        """How many questions the step's agent has asked in a row without work in between.

        Answers do not break the row; a run of the agent that ended with an
        outcome other than a question does, and so does a question asked from
        a different head of the branch than the one before it (it committed
        in between). A person's unblock starts a new row: the runs before it
        are not counted (sprint 70 final review), or the bound, once reached,
        would block every later question of the task.
        """

        unblocked_on = {
            event.run_id
            for event in self.store.list_events(task_id=task.id)
            if event.event_type == "human.task_unblocked"
        }
        count = 0
        later_head: str | None = None
        for earlier in reversed(self.store.list_runs(task_id=task.id)):
            if earlier.id in unblocked_on:
                # The unblock's event is on the latest run when it was made.
                break
            if earlier.workflow_step != step or earlier.role_id == ANSWER_ROLE:
                continue
            if earlier.role_id.startswith("_builtin:") or earlier.status != "completed":
                continue
            if earlier.outcome != ASK:
                if earlier.outcome not in (None, "", ERROR):
                    break
                continue
            if count and later_head and earlier.commit_sha and earlier.commit_sha != later_head:
                break
            count += 1
            later_head = earlier.commit_sha or later_head
        return count

    def _wait_for_answer(
        self,
        project: Project,
        task: Task,
        run: Run,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Park a task at the step that asked a person a question.

        It waits ``blocked``, at ``step``, with its lease let go, and gives
        its place back: it holds the tasks that depend on it or conflict
        with it, and, when the question asks for the project's scope, the
        project's queue (ADR-0053 decision 6). The visit that asked did no work
        the step is charged for: the question is not a visit, so the count
        is given back and the step, run again with the answer, takes it up.
        """

        counts = dict(task.step_visit_counts)
        if counts.get(step, 0) > 0:
            counts[step] -= 1
        task.step_visit_counts = counts
        task.status = "blocked"
        task.blocked_reason = QUESTION_BLOCKED_REASON
        question = question_of(run.record) or {}
        block = Block(kind="question", step=step, resume_at=step)
        if question.get("scope") == "project":
            # The agent said the answer concerns every task: nothing new
            # starts until it is answered (ADR-0053 decision 6).
            block = block.with_scope("project", by=f"agent:{run.role_id}", at=utc_now_text())
        task.block = block
        move_task(task, step, made_by=STEP, outcome=ASK, run_id=run.id, subject=run.commit_sha)
        task.workflow_carried_output = carried_output
        self.tasks.save(task)
        self.records.emit_event(run, ASKED_EVENT, {"step": step, "role_id": run.role_id, **question})
        self.records.emit_event(
            run,
            "workflow.paused",
            {
                "step": step,
                "reason": "question",
                # The question itself, so a notice can say it (FOR-230).
                "question": question.get("question"),
                # Its options, so the notice says how it is answered: by
                # number where there are some, in words where there are none.
                "options": list(question.get("options") or []),
                "notify": self.records.notification_policy(project, task),
            },
        )
        self.leases.release(task, project)
        return self.store.get_task(task.id) or task

    def run_from_step(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Execute a workflow from one step until completion or a block."""

        try:
            return self._run_workflow_steps(
                project,
                workflow,
                task,
                step=step,
                carried_output=carried_output,
            )
        except TaskCancelledError:
            # An operator cancelled the task while a step was running or
            # between two writes. Their decision stands: settle what the
            # engine left open and walk away without touching the task.
            return self._abandon_cancelled_task(project, task)
        except (
            EngineCommandInterrupt,
            EngineShutdown,
            KeyboardInterrupt,
            LeaseLostError,
            QuotaPauseError,
        ):
            # Each of these settles its own run on the way out.
            raise
        except FencedWriteError as exc:
            raise self._lease_lost(task, exc) from exc
        except Exception as exc:
            # Anything else escaped between a run being opened and closed (a
            # git failure in a built-in, an unknown built-in, a bookkeeping
            # error). Left ``running``, the run made the task refuse to start
            # again until the stale-run window passed.
            try:
                self._settle_open_runs(
                    task.id, detail=f"Step failed with an engine error: {exc}"
                )
            except FencedWriteError as fenced:
                # The error came after a takeover: the runs are the new
                # holder's to settle. Say that, not the error that hid it.
                raise self._lease_lost(task, fenced) from exc
            raise

    def _lease_lost(self, task: Task, exc: FencedWriteError) -> LeaseLostError:
        """The lost lease a refused write means: the task is another engine's now.

        Walks away without writing, as a refused renewal does. The fence is
        lifted only here, after the refusal, never before a write.
        """

        self.leases.forget(task.id)
        return LeaseLostError(
            f"Lease on task {task.id!r} lapsed or was taken over by another engine; "
            f"this engine's write was refused and it stops. {exc}"
        )

    def _settle_open_runs(self, task_id: str, *, detail: str) -> None:
        """Mark every run still ``running`` for a task as failed."""

        for run in self.store.list_runs(task_id=task_id, status="running"):
            self.records.complete_run(
                run,
                status="failed",
                outcome=ERROR,
                detail=detail,
                session_id=self.records.session_id_from_events(run) or run.session_id,
                failure_type="infrastructure",
            )

    def _abandon_cancelled_task(self, project: Project, task: Task) -> Task:
        """Close the engine's open work on a task an operator cancelled."""

        for run in self.store.list_runs(task_id=task.id):
            if run.status == "running":
                self.records.complete_run(
                    run,
                    status="killed",
                    outcome=ERROR,
                    detail="Task was cancelled while this step was running.",
                    session_id=run.session_id,
                )
        self.leases.release(task, project)
        refreshed = self.store.get_task(task.id)
        if refreshed is None:
            raise OrchestratorError(f"Task {task.id!r} disappeared during execution.")
        return refreshed

    def _run_workflow_steps(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Run a task's steps (``_run_steps``), giving back its step's resources however it stops.

        A step gives back its resources as soon as it ends; this is for the
        ways a step's work stops before that (a limit, a Stop, a shutdown,
        an error). A killed engine gives back nothing: its holds lapse.
        """

        try:
            return self._run_steps(
                project, workflow, task, step=step, carried_output=carried_output
            )
        finally:
            self.step_resources.give_back(task.id)

    def _run_steps(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Run a task through its workflow from ``step`` until it stops.

        One pass of the loop is one step: check the task is still the
        engine's to work on, check its worktree and its limits, refresh its
        branch, run the step, record what happened, and follow the
        transition. Each of those is a method below. The project is read
        again for each step, so a setting a person changed while the task
        ran is used from its next step (FOR-F174), and so are the project's
        roles (FOR-F263); one step uses one reading.
        """

        current_task = self.store.get_task(task.id) or task
        current_step = step
        session_ids: dict[tuple[str, str], str] = {}

        while current_step is not None:
            project = self.store.get_project(project.id) or project
            # A step only starts for a task that is still the engine's to
            # work on. A person may have cancelled or blocked it, and an
            # agent may have reported a blocker during the previous step.
            stored = self.tasks.adopt_operator_changes(current_task)
            if stored.status == "cancelled":
                raise TaskCancelledError(current_task.id)
            if stored.status == "blocked":
                current_task.status = stored.status
                current_task.blocked_reason = stored.blocked_reason
                self.leases.release(current_task, project)
                return stored
            # A user's hold stops the task here, before its next step
            # (ADR-0043): built-in steps too, so a held task never merges or
            # becomes done, and nothing that waits for it starts.
            if hold_of(self.store, current_task) is not None:
                return self._park_held_task(
                    project, current_task, step=current_step, carried_output=carried_output
                )

            # At the day's limit no new step starts: the task waits at this
            # one, as at a pause, until tomorrow or until the limit is raised.
            if self.day_limit.reached(project) is not None:
                return self._park_held_task(
                    project, current_task, step=current_step, carried_output=carried_output
                )

            # A role a person changed is the next step's; the workflow stays
            # the one the task started with, loaded with the roles of now.
            if self._refresh_definitions is not None and self._refresh_definitions(project.id):
                workflow = self._workflow_with_roles_of_now(current_task, workflow)

            step_def = workflow.get_step(current_step)
            if step_def is None:
                raise OrchestratorError(
                    f"Workflow {workflow.id!r} is missing step {current_step!r}."
                )
            # A spent usage window stops only the steps of its backend: the
            # task waits at this one, resumable, no visit counted, and the
            # engine goes on with the steps that need another backend or none.
            if not self._step_backend_available(step_def):
                return self._park_for_models(
                    project, current_task, step=current_step, carried_output=carried_output
                )

            # A merge lands only the commit its gate approved. A branch that
            # moved since has commits nobody tested or reviewed: it goes back
            # to the step a branch brought up to date goes to (test), then
            # review and the gate, for a person to decide on the new head.
            moved = self._moved_since_approval(project, workflow, current_task, step_def)
            if moved is not None:
                gate_step, approved, now_at = moved
                detail = (
                    f"The branch moved after it was approved: approved at {approved[:7]}, "
                    f"it is now at {now_at[:7]}. It goes back to be tested and reviewed."
                )
                payload = {
                    "branch": current_task.branch_name,
                    "target": project.default_branch,
                    "reason": "moved_after_approval",
                    "approved_sha": approved,
                    "head_sha": now_at,
                    "gate_step": gate_step,
                }
                # The approval the branch has moved past is what this end was read from.
                approved_by = approval_records(
                    self.store.facts(current_task.id, names=(GATE_DECISION,)),
                    self.store.transitions(current_task.id),
                    approved,
                    {gate_step},
                )
                # Where the routes depend on facts, the one they choose.
                updated, choice = resolve_route(
                    workflow, project, current_task, current_step, "completion:updated", store=self.store
                )
                retest = updated.to_step if updated is not None else None
                if retest is not None and workflow.get_step(retest) is not None:
                    run = self.records.create_system_run(
                        current_task,
                        workflow_step=current_step,
                        outcome="updated",
                        detail=detail,
                    )
                    if choice is not None:
                        record_route_taken(self.records, current_task, current_step, choice)
                    self.records.emit_event(
                        run, "engine.merge_retest", {**payload, "retest_step": retest}
                    )
                    move_task(
                        current_task,
                        retest,
                        made_by=STEP,
                        outcome="updated",
                        subject=now_at,
                        run_id=run.id,
                        route=route_record(choice),
                        rested_on=approved_by,
                    )
                    current_task.workflow_carried_output = None
                    self.tasks.save(current_task)
                    current_step = retest
                    carried_output = None
                    continue
                # Back to the gate, for a person to decide on the new head.
                move_task(
                    current_task,
                    gate_step,
                    made_by=STEP,
                    outcome="updated",
                    subject=now_at,
                    rested_on=approved_by,
                )
                current_task.workflow_carried_output = None
                self._block_at_step(
                    current_task,
                    current_step,
                    detail=detail + " Review the new version and decide again.",
                    kind="gate",
                    event_type="engine.merge_blocked",
                    payload=payload,
                )
                break
            default_branch = project.default_branch
            original_default_sha = head_sha(project.repo_path, f"refs/heads/{default_branch}")
            refreshed_default_sha: str | None = None
            # The merge and mark-done steps work in the integration tree; every
            # other step works in the task's own.
            uses_task_tree = bool(current_task.branch_name) and step_def.role not in {
                "_builtin:merge",
                "_builtin:mark_done",
            }

            if uses_task_tree:
                problem = self._task_worktree_problem(project, current_task)
                if problem is not None:
                    self._block_at_step(
                        current_task,
                        current_step,
                        detail=problem,
                        kind="branch",
                        event_type="engine.branch_violation",
                        payload={"branch": current_task.branch_name, "detail": problem},
                        clear_resume_point=True,
                    )
                    break

            # The branch head a step starts from, for the write-scope check
            # after it: only a role that declares a scope narrower than "all".
            scoped_role = (
                self.roles.get(step_def.role)
                if uses_task_tree and not step_def.role.startswith("_builtin:")
                else None
            )
            checks_scope = needs_check(scoped_role)
            # The same head is where a freeze, or a change to a frozen file, is counted from.
            tracks_frozen = uses_task_tree and not step_def.role.startswith("_builtin:") and needs_head(
                current_task, freezes=step_def.freeze
            )
            keeps_start = checks_scope or tracks_frozen
            scope_before: str | None = None
            dirty_before: dict[str, str] | None = None

            # A step's own cap is checked first, before the step is entered
            # and counted: a person decides (ADR-0041 section 3). A step that
            # moves up its models gets room for those failures, as the
            # project's max_step_visits does: they are the ladder's, not rounds.
            prior_visits = current_task.step_visit_counts.get(current_step, 0)
            if step_def.max_visits is not None and prior_visits >= step_def.max_visits + self._ladder_visits(
                current_task, current_step, workflow
            ):
                # Which frozen files are touched now, at a step that freezes
                # (the one whose decision an acceptance stands for): only an
                # acceptance of every one of them takes Unblock past the step
                # (history/capped.py). Any other capped step runs once more.
                touched = (
                    touched_at_cap(project.repo_path, current_task, default_branch)
                    if step_def.freeze
                    else []
                )
                reason = step_cap_reason(current_step, step_def.max_visits)
                reason += self._sent_back_words(current_task, current_step)
                if step_def.freeze or current_task.frozen:
                    # Say what Unblock will do where an acceptance may matter.
                    reason += self._cap_words(project, current_task, workflow, current_step, touched)
                # The resume point is this step, whatever cleared it before
                # (a resumed run starts with none): unblocking runs it once more.
                if current_task.workflow_current_step != current_step:
                    move_task(
                        current_task,
                        current_step,
                        made_by=STEP,
                        outcome="start",
                        subject=self._task_head(project, current_task),
                    )
                self._block_at_step(
                    current_task,
                    current_step,
                    detail=reason,
                    kind="step_cap",
                    event_type=STEP_CAP_EVENT,
                    payload={
                        "step": current_step,
                        "visit_count": prior_visits,
                        "max_visits": step_def.max_visits,
                        "touched": touched,
                        "reason": reason,
                    },
                    attention_trigger="loop_limit",
                )
                break

            # The step's resources, all of them or none, before it is
            # counted (ADR-0051 decision 9). A step that cannot take them
            # waits at this step, keeping its place, and the engine goes on.
            try:
                hold = self.step_resources.take(
                    project, current_task, step_def, backend=self.step_backend(step_def)
                )
            except StepResourcesError as exc:
                self._block_at_step(
                    current_task,
                    current_step,
                    detail=str(exc),
                    kind="resource_refused",
                    event_type=RESOURCE_REFUSED_EVENT,
                    payload={"step": current_step, "reason": str(exc)},
                )
                break
            if not hold.ready:
                return self._park_for_resources(
                    project, current_task, step=current_step, carried_output=carried_output
                )

            visit_count = prior_visits + 1
            current_task.step_visit_counts[current_step] = visit_count
            # The visit's own number, apart from the cap's count: its moves
            # and facts are written under it (FOR-F120).
            current_task.start_visit(current_step)
            self.tasks.save(current_task)

            settings = resolve_project_settings(project)
            # A step with several models blocks after its last model fails
            # (ADR-0041); its visit limit makes room for those failures, and
            # still bounds a step that keeps dying without failing.
            limit = self._limit_reached(
                current_task,
                current_step,
                visit_count,
                settings,
                extra_visits=self._ladder_visits(current_task, current_step, workflow),
            )
            if limit is not None:
                self._block_at_step(current_task, current_step, kind="project_limit", **limit)
                break

            exhausted = self._models_exhausted(project, current_task, step_def, current_step)
            if exhausted is not None:
                self._block_at_step(current_task, current_step, kind="models_exhausted", **exhausted)
                break

            branch_sync_event: tuple[str, dict[str, Any]] | None = None
            if uses_task_tree:
                (
                    carried_output,
                    branch_sync_event,
                ) = prepare_task_branch_for_step(
                    project=project,
                    task=current_task,
                    step=current_step,
                    carried_output=carried_output,
                    reconciles=current_step in workflow.merge_conflict_steps(),
                )
                # What the refresh may just have merged into the task branch.
                refreshed_default_sha = head_sha(
                    project.repo_path, f"refs/heads/{default_branch}"
                )

            # The step the task runs now: its first (from no step), or the
            # one a move already put it at (no new move).
            if current_task.workflow_current_step != current_step:
                move_task(
                    current_task,
                    current_step,
                    made_by=STEP,
                    outcome="start",
                    subject=self._task_head(project, current_task),
                )
            current_task.workflow_carried_output = carried_output
            self.tasks.save(current_task)

            # Poll *after* the resume point is persisted: an interrupt here
            # must leave the task resumable at the step it was about to run,
            # not at the one it already finished.
            self._poll_commands(current_task.id)

            if keeps_start:
                # Written only now, right before the step runs: a block before
                # this point (a cap, a limit, no model left) leaves none.
                scope_before, dirty_before = self._note_step_start(
                    project, current_task, current_step, scoped_role if checks_scope else None
                )
            elif current_task.step_start_step is not None:
                # A start noted while the role had a scope (or the task had
                # frozen files) that it no longer has: nothing is checked from it.
                current_task.clear_step_start()
                self.tasks.save(current_task)

            if step_def.role == "_builtin:human_gate":
                executed = self._run_human_gate_step(
                    project,
                    current_task,
                    step_def,
                    step=current_step,
                    visit_count=visit_count,
                    carried_output=carried_output,
                    workflow=workflow,
                )
                if executed is None:
                    # Waiting for a person: the task is paused, not finished.
                    return current_task
            elif step_def.role.startswith("_builtin:"):
                executed = self._run_builtin_step(
                    project,
                    current_task,
                    step_def,
                    step=current_step,
                    visit_count=visit_count,
                    carried_output=carried_output,
                    workflow=workflow,
                )
            else:
                executed = self._run_agent_step(
                    project,
                    current_task,
                    step_def,
                    step=current_step,
                    visit_count=visit_count,
                    carried_output=carried_output,
                    branch_sync_event=branch_sync_event,
                    session_ids=session_ids,
                )
            run, outcome, detail = executed
            # The step has ended: what it held is another's to take now.
            self.step_resources.give_back(current_task.id)

            self._record_step_completed(
                run, project, current_task, step_def, current_step, outcome, settings
            )
            # What the step established is already in the ledger: each fact was
            # written with the record of what it records, as the step made it
            # (``step_facts.py``, ADR-0053 decision 3). Nothing waits in memory
            # for the step's closing write, so an error or a stop from here on,
            # or a cancel, loses none (FOR-F114, FOR-F119).

            # After every step: the task's own work must not be on the default
            # branch before the merge step puts it there. The default branch
            # itself may move (an operator commits, another task merges); that
            # is none of this task's business. ADR-0012.
            leaked_commits: tuple[str, ...] = ()
            if step_def.role != "_builtin:merge" and current_task.branch_name:
                synced_default_shas = (
                    tuple(
                        str(event.payload["target_sha"])
                        for event in self.store.list_events(run_id=run.id)
                        if event.event_type == "engine.branch_sync"
                        and event.payload.get("target_sha")
                    )
                    if step_def.role == "_builtin:run_tests"
                    else ()
                )
                leaked_commits = task_commits_on_default_branch(
                    project.repo_path,
                    task_branch=current_task.branch_name,
                    default_branch=default_branch,
                    default_shas_seen=(
                        original_default_sha,
                        refreshed_default_sha,
                        *synced_default_shas,
                    ),
                    worktree_path=current_task.worktree_path,
                )
            if leaked_commits:
                leak_detail = (
                    f"{len(leaked_commits)} commit(s) from task branch "
                    f"{current_task.branch_name!r} are on {default_branch!r} before the "
                    f"merge step (first: {leaked_commits[0][:12]}). The task's work must "
                    "reach the default branch only through the workflow's merge."
                )
                self._block_at_step(
                    current_task,
                    current_step,
                    detail=leak_detail,
                    kind="branch",
                    event_type="engine.branch_violation",
                    payload={
                        "branch": default_branch,
                        "detail": leak_detail,
                        "commits": list(leaked_commits[:20]),
                    },
                    clear_resume_point=True,
                    step_ran=True,
                )
                break

            if checks_scope and scoped_role is not None and current_task.branch_name:
                violation = check_write_scope(
                    project.repo_path,
                    role=scoped_role,
                    step=current_step,
                    branch=current_task.branch_name,
                    default_branch=default_branch,
                    before=scope_before,
                    worktree_path=current_task.worktree_path,
                    dirty_before=dirty_before,
                    exempt=current_task.frozen.files,
                )
                if violation is not None:
                    # Unblocking accepts the commits and files and starts the
                    # workflow over, as for other blocks (the start head is
                    # dropped then, see Mutations.unblock_task).
                    self._block_at_step(
                        current_task,
                        current_step,
                        detail=violation.reason,
                        kind="write_scope",
                        event_type="engine.write_scope_violation",
                        payload=violation.payload,
                        start_checked=True,
                        write_scope=violation.payload,
                    )
                    break

            planned = plan_fields(run.record) if outcome == "done" else None
            checked_before: Mapping[str, Any] | None = None
            if planned is not None:
                # Judged against the criteria as a person may have changed them during the step.
                self.tasks.adopt_operator_changes(current_task)
                planned_at = branch_head(project.repo_path, current_task.branch_name)
                judge_plan = partial(
                    plan_problems,
                    project.repo_path,
                    current_task,
                    planned,
                    before=scope_before,
                    after=planned_at,
                    default_branch=default_branch,
                    runs=self.store.list_runs(task_id=current_task.id),
                    run=run,
                )
                problems = judge_plan()
                if not problems:
                    # The plan's checks must fail before the work starts. The run takes
                    # its time: criteria a person changed meanwhile are judged again.
                    judged = current_task.acceptance_criteria
                    checked_before = self._check_plan_before_work(
                        project,
                        workflow,
                        current_task,
                        run,
                        planned,
                        step=current_step,
                        before=scope_before,
                        commit=planned_at,
                    )
                    self.tasks.adopt_operator_changes(current_task)
                    if current_task.acceptance_criteria != judged:
                        problems = judge_plan()
                if problems:
                    # Not applied, so it is not "the plan" for any prompt or page.
                    reason = "The plan was refused, and the task blocked: " + "; ".join(problems)
                    self._block_at_step(
                        current_task,
                        current_step,
                        detail=reason,
                        kind="plan_refused",
                        event_type="engine.plan_refused",
                        payload={"problems": problems, "plan_run_id": run.id},
                        step_ran=True,
                    )
                    break
            if planned is not None and planned.get("accept") and current_task.frozen:
                # The planner accepts the developer's version of these files as
                # it is: pinned as ``foreman task accept-frozen`` pins them, and
                # recorded as the planner step's. Before this step's own commits
                # are frozen, and before anything is applied.
                try:
                    accepted = accept_frozen(
                        project.repo_path,
                        current_task,
                        default_branch=default_branch,
                        paths=[str(path) for path in planned["accept"]],
                    )
                except (ValueError, GitError) as exc:
                    reason = f"The plan was refused, and the task blocked: it accepts frozen files, but {exc}"
                    self._block_at_step(
                        current_task,
                        current_step,
                        detail=reason,
                        kind="plan_refused",
                        event_type="engine.plan_refused",
                        payload={"problems": [str(exc)], "plan_run_id": run.id},
                        step_ran=True,
                    )
                    break
                if accepted:
                    line = (
                        f"The planner accepted the change to {len(accepted)} frozen "
                        f"file{'s' if len(accepted) != 1 else ''} as it is: " + ", ".join(accepted)
                    )
                    recorded = self.records.create_system_run(
                        current_task, workflow_step=current_step, outcome="success", detail=line
                    )
                    self.records.emit_event(
                        recorded,
                        FROZEN_ACCEPTED_BY_STEP_EVENT,
                        {
                            "step": current_step,
                            "role": step_def.role,
                            "by": step_def.role,
                            "plan_run_id": run.id,
                            "files": accepted,
                            "count": len(accepted),
                            "commit": current_task.frozen.commit,
                            "still_touched": [t.path for t in current_task.frozen.touched],
                            "reason": line,
                        },
                    )
                    self.tasks.save(current_task)
            if tracks_frozen and current_task.branch_name:
                # After the write-scope check: a step that was blocked there
                # froze nothing. The change is stored before a route is chosen,
                # so a route on ``frozen_touched`` sees it.
                changed = settle_frozen(
                    project.repo_path,
                    current_task,
                    step=current_step,
                    freezes=step_def.freeze,
                    outcome=outcome,
                    before=scope_before,
                    default_branch=default_branch,
                )
                if changed is not None:
                    # A line of its own in the Activity, as a route taken is.
                    recorded = self.records.create_system_run(
                        current_task, workflow_step=current_step, outcome="success", detail=changed.line
                    )
                    self.records.emit_event(
                        recorded, changed.event_type, {**changed.payload, "reason": changed.line}
                    )
                if changed is not None or step_def.freeze:
                    self.tasks.save(current_task)

            if planned is not None and sent_back(checked_before):
                # Not applied: a check did not fail, and the planner is told which.
                # Its files are frozen as any plan's are, and are its own to rewrite.
                carried_output = self._send_plan_back(
                    project, current_task, run, planned, step=current_step
                )
                self.leases.renew(current_task, project)
                continue

            if planned is not None:
                # The planner wrote the criteria: the task has them now, so
                # ``no_criteria`` no longer holds for the routes after it.
                # Criteria are a person's column too: written whole, after the
                # check above read what they changed during the step.
                summary = apply_plan(current_task, planned)
                recorded = self.records.create_system_run(
                    current_task, workflow_step=current_step, outcome="success", detail=summary.line
                )
                self.records.emit_event(
                    recorded,
                    PLAN_EVENT,
                    {**summary.payload(step=current_step), "plan_run_id": run.id, "reason": summary.line},
                )
                self.tasks.save(current_task, include_definition=True)
                # What goes on to the developer is the planner's decision about a
                # frozen change, never its summary or reasoning (ADR-0040 principle 3).
                detail = plan_decision(planned)

            if keeps_start and current_task.step_start_step is not None:
                # The checks have run: the step's commits are accounted for.
                current_task.clear_step_start()
                self.tasks.save(current_task)

            if outcome == ASK:
                # The step asked a person: the task waits, and the step runs
                # again with the answer (ADR-0041 section 4). Only after the
                # branch-leak check: a step that asked is checked like any other,
                # or its leaked commits would look like the default branch
                # merely moving once it runs again (sprint 69 review).
                asked = self._asks_in_a_row(current_task, current_step)
                if asked > MAX_ASKS_IN_A_ROW:
                    # Each ask gives its visit back, so no cap on visits would
                    # ever stop an agent that only asks.
                    reason = asks_exceeded_reason(
                        current_step, asked, question_of(run.record) or {}
                    )
                    self._block_at_step(
                        current_task,
                        current_step,
                        detail=reason,
                        kind="asks_exceeded",
                        event_type=ASKS_EXCEEDED_EVENT,
                        payload={
                            "step": current_step,
                            "asks": asked,
                            "max_asks": MAX_ASKS_IN_A_ROW,
                            "reason": reason,
                        },
                        step_ran=True,
                    )
                    break
                return self._wait_for_answer(
                    project, current_task, run, step=current_step, carried_output=carried_output
                )

            # Choose the route before anything is charged or saved: a route on
            # change facts reads git, and a failure there must leave the step
            # that finished as finished (unblocking resumes at the route).
            # A label added while the step ran is the route's to see.
            self.tasks.adopt_edits(current_task)
            try:
                route = resolve_route(
                    workflow, project, current_task, current_step, f"completion:{outcome}", store=self.store
                )
            except GitError as exc:
                reason = f"The route after step {current_step!r} could not be chosen: {exc}"
                self._block_at_step(
                    current_task,
                    current_step,
                    detail=reason,
                    kind="route_unreadable",
                    event_type=ROUTE_UNREADABLE_EVENT,
                    payload={
                        "step": current_step,
                        "outcome": outcome,
                        "trigger": f"completion:{outcome}",
                        "reason": reason,
                        "carried_output": detail,
                    },
                    step_ran=True,
                    route={"trigger": f"completion:{outcome}", "carried_output": detail},
                )
                break
            # The route chosen here is the one taken: it is not read again.
            failed_step = self._charge_failure(
                project, workflow, current_task, run, step_def, current_step, outcome, route=route
            )
            # A gate that ended without a person was answered by its setting.
            answered_by_policy = step_def.role == "_builtin:human_gate"
            # What a built-in step announces is written with the move out of
            # it; what it removes goes once that write is made.
            after_close = self._closing_work(run, current_task)
            current_step, carried_output = self._follow_transition(
                project,
                workflow,
                current_task,
                run,
                step=current_step,
                outcome=outcome,
                detail=detail,
                failed_step=failed_step,
                route=route,
                made_by=POLICY if answered_by_policy else STEP,
                actor=f"{step_def.policy}=auto" if answered_by_policy else None,
            )
            self._after_closing_write(run, current_task, after_close)

            # Renew lease after each step (heartbeat during workflow execution).
            if current_step is not None:
                self.leases.renew(current_task, project)

        # Every path that parks a task leaves it ``blocked``: a gate, a loop
        # or cost limit, a failed guard. A parked task is not being worked on,
        # so nothing may keep holding (and heartbeating) its lease.
        if current_task.status == "blocked":
            self.leases.release(current_task, project)

        return current_task

    def step_backend(self, step_def: WorkflowStep) -> str | None:
        """An agent step's backend, its role's; None for a built-in or a role not known.

        The server's cap on that backend's steps (``max_parallel_steps``) is
        taken with the step's resources.
        """

        if step_def.role.startswith("_builtin:"):
            return None
        role = self.roles.get(step_def.role)
        return role.agent.backend if role is not None else None

    def _step_backend_available(self, step_def: WorkflowStep) -> bool:
        """Whether a step may start now: a built-in, or its role's backend serves.

        See ``backend_available``. A role the registry does not know is let
        through: running it raises the error that names it.
        """

        if self.backend_available is None or step_def.role.startswith("_builtin:"):
            return True
        role = self.roles.get(step_def.role)
        return role is None or self.backend_available(role.agent.backend)

    def _park_for_models(
        self,
        project: Project,
        task: Task,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Leave a task waiting at an agent step until its backend serves again.

        As a quota pause leaves it: ``in_progress`` at ``step`` with its
        carried output, no visit counted, its lease released, so the first
        pass after the reset (or after `foreman engine retry`) resumes it.
        """

        task.status = "in_progress"
        move_task(task, step, made_by=STEP, outcome="wait")
        task.workflow_carried_output = carried_output
        self.tasks.save(task)
        self.leases.release(task, project)
        return self.store.get_task(task.id) or task

    def _park_for_resources(
        self,
        project: Project,
        task: Task,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Leave a task waiting at ``step`` for its resources, resumable there.

        As a spent usage window leaves it: ``in_progress`` at ``step`` with
        its carried output, no visit counted, its lease let go. Its open wait
        keeps its place: no other task starts in it, and the task choice
        takes it again when its resources can be taken (``still_waits``).
        """

        task.status = "in_progress"
        move_task(task, step, made_by=STEP, outcome="wait")
        task.workflow_carried_output = carried_output
        self.tasks.save(task)
        self.leases.release(task, project)
        return self.store.get_task(task.id) or task

    def _park_held_task(
        self,
        project: Project,
        task: Task,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Leave a held task waiting at ``step``, resumable, and let it go.

        A Block that waited for the step to end is applied now: the task
        becomes ``blocked`` with its reason. A pause, or a block on the
        sprint or the workspace, leaves it ``in_progress`` at ``step``, no
        visit counted, so Resume (or Unblock) carries on from there.
        """

        self._settle_requested_block(project, task)
        reason = self.store.apply_requested_block(task.id, subject=self._task_head(project, task))
        if reason is not None:
            self.leases.release(task, project)
            blocked = self.store.get_task(task.id) or task
            # Unblock starts the workflow over, as for any blocked task.
            return blocked
        task.status = "in_progress"
        move_task(task, step, made_by=STEP, outcome="wait")
        task.workflow_carried_output = carried_output
        self.tasks.save(task)
        self.leases.release(task, project)
        return self.store.get_task(task.id) or task

    def _cap_words(
        self,
        project: Project,
        task: Task,
        workflow: WorkflowDefinition,
        step: str,
        touched: list[str],
    ) -> str:
        """What Unblock does at a step about to be capped, for the block's reason.

        The step named is the one the facts lead to once the change is
        accepted (nothing touched, and a planner's plan applied); none is
        named when they cannot be read.
        """

        if not touched:
            return cap_words(touched, after_step=None, needs_plan=False)
        step_def = workflow.get_step(step)
        events = self.store.list_events(task_id=task.id)
        needs_plan = (
            step_def is not None
            and records_plan(self.roles.get(step_def.role))
            and not applied_plan_run_ids(events)
        )
        after: str | None = None
        if not needs_plan:
            try:
                after, _ = route_past_cap(
                    workflow, project, task, step, store=self.store, frozen_touched=False
                )
            except (GitError, ValueError):
                after = None
        return cap_words(touched, after_step=after, needs_plan=needs_plan)

    def _task_head(self, project: Project | None, task: Task) -> str:
        """The commit an engine's move names as its subject (ADR-0053 decision 3).

        ``move_subject`` (``history/subjects.py``) decides it, the one rule
        for the engine's moves and a person's: the branch head, else the
        recorded merge, else the last commit a run recorded, else
        ``NO_COMMIT``. A git error is no error here: a move is never refused
        for its subject.
        """

        return move_subject(self.store, project, task)

    def _block_at_step(
        self,
        task: Task,
        step: str,
        *,
        kind: str | None = None,
        detail: str,
        event_type: str,
        payload: dict[str, Any],
        attention_trigger: str | None = None,
        clear_resume_point: bool = False,
        start_checked: bool = False,
        step_ran: bool = False,
        route: dict[str, Any] | None = None,
        write_scope: dict[str, Any] | None = None,
    ) -> None:
        """Park a task as blocked at a step, with a system run saying why.

        The block is written on the task: ``kind`` (``domain/blocks.py``;
        by default the kind of the event it is recorded with), the step, and
        what carrying on needs (``route``, ``write_scope``; the step to resume
        at for a kind that resumes).

        ``clear_resume_point`` is for a state the task cannot simply be
        resumed from (its branch or worktree is wrong); a limit leaves the
        resume point so raising the limit lets the task carry on.

        A stored step start is never dropped unchecked: whatever the reason,
        a start that no check has consumed (a step that was cut off) has its
        checks run first, and what they find is added to the reason.
        ``start_checked`` is for the block of the write-scope check itself,
        which has just run them. ``step_ran`` is for a block of a step that
        ended and was refused (a leak, a refused plan): it freezes nothing.
        """

        account = None
        project = self.store.get_project(task.project_id)
        parked_at = None if clear_resume_point else task.workflow_current_step
        block = engine_block(
            self._task_workflow_or_none(task),
            kind or BLOCK_KIND_OF_EVENT[event_type],
            step=step,
            parked_at=parked_at,
            route=route,
            write_scope=write_scope,
        )
        if block.kind in PROJECT_SCOPED_KINDS:
            # Its cause is not the task's own: every task that reaches the
            # step meets it, so nothing new starts until it ends (ADR-0053
            # decision 6).
            block = block.with_scope("project", by=ENGINE_SCOPE_SETTER, at=utc_now_text())
        if start_checked:
            task.clear_step_start()
        else:
            account = account_for_step_start(
                self.store,
                project,
                task,
                roles=self.roles,
                workflows=self.workflows,
                step_ended=step_ran,
            )
            if account is not None:
                detail = with_reason(detail, account) or detail
        run = self.records.create_system_run(
            task,
            workflow_step=step,
            outcome="blocked",
            detail=detail,
            attention_trigger=attention_trigger,
        )
        self.records.emit_event(run, event_type, payload)
        if account is not None:
            record_account(self.records, task, run, account, detail)
        task.status = "blocked"
        task.blocked_reason = detail
        task.block = account.on(block) if account is not None else block
        if clear_resume_point:
            move_task(
                task,
                None,
                made_by=STEP,
                outcome="blocked",
                reason=detail,
                run_id=run.id,
                subject=self._task_head(project, task),
            )
            task.workflow_carried_output = None
        self.tasks.save(task)

    def _workflow_with_roles_of_now(
        self, task: Task, workflow: WorkflowDefinition
    ) -> WorkflowDefinition:
        """The definition the task pinned, loaded again after its project's roles changed.

        ``workflow`` when it has none pinned. Raises
        :class:`OrchestratorError` when it no longer loads (a role it names
        was removed): the engine blocks the task at the step it was to run.
        """

        if self.store.workflow_instance(TASK, task.id) is None:
            return workflow
        try:
            return (
                task_workflow(self.store, task, roles=self.roles, workflows=self.workflows)
                or workflow
            )
        except WorkflowLoadError as exc:
            raise OrchestratorError(str(exc)) from exc

    def _task_workflow_or_none(self, task: Task) -> WorkflowDefinition | None:
        """The task's workflow (the one it started with), or None when it cannot be read."""

        try:
            return task_workflow(self.store, task, roles=self.roles, workflows=self.workflows)
        except Exception:  # noqa: BLE001 - a block's record then names no gate
            return None

    def _settle_requested_block(self, project: Project, task: Task) -> None:
        """Check a cut-off step's range before a waiting Block is applied (never dropped unchecked)."""

        fresh = self.store.get_task(task.id)
        if fresh is None or not fresh.block_requested:
            return
        step = fresh.step_start_step or fresh.workflow_current_step or "orchestrator"
        account = account_for_step_start(
            self.store, project, fresh, roles=self.roles, workflows=self.workflows
        )
        if account is None:
            return
        reason = with_reason(fresh.block_requested, account) or fresh.block_requested
        self.tasks.save(fresh)
        self.store.request_task_block(
            fresh.id, reason=reason, block=account.on(fresh.requested_block or Block(kind="person"))
        )
        run = self.records.create_system_run(
            fresh, workflow_step=step, outcome="blocked", detail=reason
        )
        record_account(self.records, fresh, run, account, reason)

    def _note_step_start(
        self, project: Project, task: Task, step: str, scoped: RoleDefinition | None
    ) -> tuple[str | None, dict[str, str] | None]:
        """The branch head (and loose files) a step starts from, kept on the task.

        The same step again keeps what an earlier attempt noted: that attempt
        was cut off before its check (a pause, a restart, a lost lease), so
        its commits and files are this step's too. Returns the head (``None``
        for a branch with none yet) and, for a role that works in the
        worktree, its uncommitted files with their hashes.
        """

        takes_snapshot = (
            scoped is not None
            and bool(task.worktree_path)
            and scoped.run_scope not in NO_WORKTREE_SCOPES
        )
        if task.step_start_step == step and task.step_start_head is not None:
            if task.step_start_dirty is None and takes_snapshot:
                # A start noted before snapshots existed, or while the role had
                # no scope: the loose files now are the ones it starts with, not
                # the step's (blaming every one of them would be wrong).
                task.step_start_dirty = uncommitted_snapshot(task.worktree_path)
                self.tasks.save(task)
            return task.step_start_head or None, task.step_start_dirty
        head = branch_head(project.repo_path, task.branch_name)
        dirty: dict[str, str] | None = None
        if takes_snapshot:
            dirty = uncommitted_snapshot(task.worktree_path)
        task.step_start_step = step
        # "" is a branch that had no head yet.
        task.step_start_head = head or ""
        task.step_start_dirty = dirty
        self.tasks.save(task)
        return head, dirty

    def write_runtime_context(
        self,
        run: Run,
        project: Project,
        *,
        context_projection: ProjectContextProjection,
    ) -> list[GivenFile]:
        """Write the files a step reads under the context directory; each with its digest, as written."""

        context_projection.write()
        for path in context_projection.written_paths:
            self.records.emit_event(
                run,
                "engine.context_write",
                {"path": relative_project_path(project, path)},
            )
        return files_written(
            context_projection.written_paths,
            name_of=lambda path: relative_project_path(project, path),
        )
