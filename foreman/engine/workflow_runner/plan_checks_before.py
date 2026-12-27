"""A plan's checks, shown to fail before the work starts (ADR the-plans-checks-fail-before-the-work).

After a planner's step, and before its plan is applied, the plan's ``test``
checks are run on the planner's commit with the project's
``chosen_tests_command``. When one passes, is skipped or does not run, the
plan is not applied and the planner's step runs again, told of each: a visit
of the step like any other, so its cap ends the round. Everything else goes
on, and the record says what was shown and what was not.

They are run only while the branch holds nothing but planners' work. A plan
made again after a developer's step (a frozen file changed) is not asked to
have checks that fail: with the work there they may pass, as they should.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Any

from ...definitions.roles import RoleDefinition
from ...definitions.workflows import RUN_TESTS_ROLE, WorkflowDefinition
from ...domain.chosen_tests import refused_name
from ...domain.errors import EngineCommandInterrupt
from ...domain.models import Project, Run, Task
from ...domain.outcomes import ERROR
from ...domain.plan_checks_before import (
    NO_SETTING,
    PLAN_CHECKS_BEFORE,
    WORK_HAD_BEGUN,
    fenced,
    headline,
    sent_back,
    sent_back_line,
    sent_back_text,
)
from ...domain.settings import settings_of
from ...domain.transitions import STEP, fact_ref, move_task
from ...history.capped import records_plan
from ...history.plans import PLAN_EVENT, PLAN_SENT_BACK_EVENT
from ...repo.git import GitError, files_at, read_file_at, tree_entry_at
from ...runner import process
from ..branch_sync import task_working_dir
from ..builtins.base import BuiltinEventRecord, BuiltinResult
from ..plan import work_beside_planners
from ..plan_checks import PlanChecks
from ..prompts import builds_on_branch
from ..step_facts import PLAN_CHECKS_RUN_EVENT
from ..step_resources import StepResourcesError
from .base import WorkflowRunnerBase

#: How often a run that waits for the tests' resources asks for them again.
RESOURCE_WAIT_SECONDS = 2.0
#: How much of why a plan last came back a capped step's reason gives.
MAX_CAP_WORDS = 1000


class PlanChecksBefore(WorkflowRunnerBase):
    """Running a plan's checks before the work, and sending back a plan whose checks do not fail."""

    def _check_plan_before_work(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        plan_run: Run,
        planned: Mapping[str, Any],
        *,
        step: str,
        before: str | None,
        commit: str | None,
    ) -> Mapping[str, Any] | None:
        """Run the plan's checks, or record why not; the fact's value, None for a plan with no ``test`` check.

        ``before`` is the branch head the planner's step began at and
        ``commit`` the one it left.
        """

        repo = project.repo_path
        if not commit or not any(entry.get("check") == "test" for entry in planned.get("criteria") or []):
            return None
        try:
            files = files_at(repo, commit)
        except GitError:
            files = None
        checks = PlanChecks.of(
            plan_run.id,
            planned,
            files=files,
            read=lambda path: read_file_at(repo, commit, path),
            frozen=task.frozen.files,
        )
        if checks is None:
            return None

        def not_run(value: Mapping[str, Any]) -> Mapping[str, Any]:
            said = sent_back_line(value) if sent_back(value) else headline(value)
            run = self.records.create_system_run(
                task,
                workflow_step=step,
                outcome="failure" if sent_back(value) else "success",
                detail=said,
                # The engine's own: what it did not run is its to say.
                agent_backend="builtin",
            )
            self._record_checks_before(run, task, step, {"checks_before": value, "head_sha": commit, "reason": said})
            return value

        def not_shown(why: str) -> Mapping[str, Any]:
            def same_file(path: str, shown_at: str) -> bool:
                try:
                    entry = tree_entry_at(repo, shown_at, path)
                    return entry is not None and entry == tree_entry_at(repo, commit, path)
                except GitError:
                    return False

            earlier = self.store.facts(task.id, names=[PLAN_CHECKS_BEFORE])
            return not_run(checks.value_not_run(why, earlier, same_file))

        if not settings_of(project).chosen_tests_command:
            return not_shown(NO_SETTING)
        if self._work_had_begun(project, task, plan_run, before):
            return not_shown(WORK_HAD_BEGUN)
        refused = {path: why for path in checks.paths if (why := refused_name(path))}
        if refused:
            return not_run(checks.value_refused(refused))
        try:
            self._take_tests_resources(project, workflow, task)
            run, result = self._run_plan_checks(project, task, checks, step=step, commit=commit)
        except StepResourcesError as exc:
            return not_shown(f"they were not run: {exc}")
        finally:
            self.step_resources.give_back(task.id)
        facts = self.store.facts(task.id, run_id=run.id, names=[PLAN_CHECKS_BEFORE])
        return facts[-1].value if facts else not_shown(result.detail.split("\n", 1)[0].rstrip("."))

    def _work_had_begun(self, project: Project, task: Task, plan_run: Run, before: str | None) -> bool:
        """Whether the branch may hold work beside the planners': a building step ran, or somebody committed."""

        runs = [run for run in self.store.list_runs(task_id=task.id) if run.id != plan_run.id]

        def builds(role: RoleDefinition | None) -> bool:
            return role is not None and builds_on_branch(role) and not records_plan(role)

        if any(builds(self.roles.get(run.role_id)) for run in runs):
            return True
        return before is not None and work_beside_planners(
            project.repo_path, runs, plan_run, head=before, default_branch=project.default_branch
        )

    def _take_tests_resources(self, project: Project, workflow: WorkflowDefinition, task: Task) -> None:
        """Hold what the workflow's test step holds, waiting for its turn here.

        The planner's step has given back its own. Leaving the step to wait,
        as a step that has not started does, would run the planner again.
        """

        tests = next((step for step in workflow.steps if step.role == RUN_TESTS_ROLE), None)
        if tests is None:
            return
        ready = False
        try:
            while not (ready := self.step_resources.take(project, task, tests).ready):
                process.raise_if_shutting_down()
                self._poll_commands(task.id)
                time.sleep(RESOURCE_WAIT_SECONDS)
        finally:
            if not ready:
                self.store.leave_resource_wait(task.id)

    def _run_plan_checks(
        self, project: Project, task: Task, checks: PlanChecks, *, step: str, commit: str
    ) -> tuple[Run, BuiltinResult]:
        """One run of the checks, on a run of the engine's own at the planner's step."""

        run = self.records.create_running_run(
            task, role_id="_builtin:orchestrator", workflow_step=step, agent_backend="builtin"
        )
        started = time.monotonic()

        def keep(record: BuiltinEventRecord) -> None:
            self._record_checks_before(run, task, step, record.payload, event_type=record.event_type)

        try:
            result = self.builtin_executor.run_checks_before(
                project=project,
                task=task,
                store=self.store,
                step_id=step,
                working_dir=task_working_dir(project, task),
                checks=checks,
                commit=commit,
                event_recorder=keep,
                interrupt_poll=lambda: self._poll_commands(task.id),
            )
        except EngineCommandInterrupt as exc:
            # Settled as a built-in step is: the task resumes at the planner's step.
            self.records.emit_event(run, "agent.killed", {"reason": str(exc), "gate_type": "command"})
            self.records.complete_run(
                run,
                status="killed",
                outcome=ERROR,
                detail=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            self.leases.release(task, project)
            raise
        process.raise_if_shutting_down()
        self.records.complete_run(
            run,
            status="completed",
            # One that could not be run is no failure of the task's: it goes on, and is said.
            outcome="failure" if result.outcome == "failure" else "success",
            detail=result.detail,
            duration_ms=int((time.monotonic() - started) * 1000),
            commit_sha=commit,
        )
        return run, result

    def _record_checks_before(
        self,
        run: Run,
        task: Task,
        step: str,
        payload: Mapping[str, Any],
        *,
        event_type: str = PLAN_CHECKS_RUN_EVENT,
    ) -> None:
        self.persist_builtin_event(
            run, BuiltinEventRecord(event_type=event_type, payload=dict(payload)), task=task, visit=task.visit_number(step)
        )

    def _send_plan_back(
        self, project: Project, task: Task, plan_run: Run, planned: Mapping[str, Any], *, step: str
    ) -> str:
        """Move the task back to the planner's step; what the planner is given: the checks, and its own plan."""

        fact = next(
            fact
            for fact in reversed(self.store.facts(task.id, names=[PLAN_CHECKS_BEFORE]))
            if fact.value["plan_run_id"] == plan_run.id
        )
        run = self.store.get_run(fact.run_id)
        assert run is not None
        self.records.emit_event(
            run,
            PLAN_SENT_BACK_EVENT,
            {"step": step, "plan_run_id": plan_run.id, "reason": sent_back_line(fact.value)},
        )
        parts = [sent_back_text(fact.value)]
        if fact.value.get("output_tail"):
            parts.append(f"The end of the run's output:\n\n{fenced(fact.value['output_tail'])}")
        parts.append(f"The plan you returned:\n\n{fenced(json.dumps(planned, ensure_ascii=False, indent=1))}")
        carried = "\n\n".join(parts)
        move_task(
            task,
            step,
            made_by=STEP,
            outcome="sent_back",
            subject=plan_run.commit_sha or self._task_head(project, task),
            run_id=plan_run.id,
            again=True,
            rested_on=(fact_ref(fact.id),),
        )
        task.workflow_carried_output = carried
        # Its commits were checked and are frozen: the next visit starts from its own head.
        task.clear_step_start()
        self.tasks.save(task)
        return carried

    def _sent_back_words(self, task: Task, step: str) -> str:
        """Why the plan last came back, for the reason of the step's cap; empty when a plan was applied since."""

        for event in reversed(self.store.list_events(task_id=task.id)):
            if event.event_type == PLAN_EVENT:
                return ""
            if event.event_type == PLAN_SENT_BACK_EVENT and event.payload.get("step") == step:
                said = str(event.payload.get("reason") or "")
                return f" {said[:MAX_CAP_WORDS]}{'...' if len(said) > MAX_CAP_WORDS else '.'}"
        return ""

