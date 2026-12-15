"""A resumed task's resume point, and a person's label edits between steps.

Each test asserts the correct behaviour: a failure shows a defect.
``test_guard_*`` tests are behaviours checked and found right. They use the
helpers of ``tests/resume_support.py``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from foreman.definitions.layers import project_definitions
from foreman.definitions.workflows import WorkflowDefinition, WorkflowStep, WorkflowTransition
from foreman.domain.models import Run, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations

from resume_support import make_store_project, now_text

CARRIED = "Text carried into the resumed step"


def resumed(sprint, project, step: str, **fields) -> Task:
    return Task(id="task-resumed", sprint_id=sprint.id, project_id=project.id, title="A resumed task",
                status="in_progress", acceptance_criteria="- Works", workflow_current_step=step,
                workflow_carried_output=CARRIED, step_visit_counts={"develop": 1, "test": 1, "review": 1},
                created_at=now_text(), **fields)


def _projects_workflow_is(store, project, wf) -> None:
    """The task runs through ``wf``: its first step pins the project's workflow (ADR-0053)."""

    if project.workflow_id != wf.id:
        project.workflow_id = wf.id
        store.save_project(project)


def run_leased(orch, project, wf, task, answer):
    _projects_workflow_is(orch.store, project, wf)
    token = orch.leases.acquire(task, project)
    assert token is not None
    with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=answer):
        return orch.run_task(project, task)


def a_costly_run(store, task, project) -> None:
    store.save_run(Run(id="run-prior", task_id=task.id, project_id=project.id, role_id="developer",
                       workflow_step="develop", status="completed", outcome="done", agent_backend="claude_code",
                       cost_usd=5.0, duration_ms=1000, created_at=now_text()))


class TestALimitReachedAtAGateStepIsNotAGateDecision:
    """A task paused just before its approval gate, resumed over the cost limit."""

    def test_unblock_carries_on_once_the_limit_is_raised(self, tmp_path: Path, database: str) -> None:
        store, project, sprint, _ = make_store_project(tmp_path, database, settings={"cost_limit_per_task_usd": 1.0})
        try:
            defs = project_definitions(store, project.id)
            wf = defs.workflows["development"]
            task = resumed(sprint, project, "merge_approval")
            store.save_task(task)
            a_costly_run(store, task, project)
            run_leased(ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows), project, wf, task,
                       lambda **_: AgentExecutionResult(outcome="approve", detail="ok", status="completed"))
            blocked = store.get_task(task.id)
            assert blocked.status == "blocked"
            assert "cost" in (blocked.blocked_reason or "").lower()
            project.settings = {**project.settings, "cost_limit_per_task_usd": 100.0}
            store.save_project(project)
            Mutations(store, via="cli", actor="alice").unblock_task(blocked)  # refused as "paused at a gate"?
            assert store.get_task(task.id).status == "todo"
        finally:
            store.close()


class TestALabelEditedDuringAStepReachesTheRouteAfterIt:
    def test_a_label_added_while_develop_runs_routes_develops_own_end(self, tmp_path: Path, database: str) -> None:
        store, project, sprint, _ = make_store_project(tmp_path, database, settings={"labels": {"security": "s"}})
        try:
            defs = project_definitions(store, project.id)
            wf = WorkflowDefinition(
                id="label-route", name="Label route", methodology="development",
                steps=(WorkflowStep(id="develop", role="developer"),
                       WorkflowStep(id="security_review", role="security_reviewer"),
                       WorkflowStep(id="done", role="_builtin:mark_done")),
                transitions=(
                    WorkflowTransition(from_step="develop", trigger="completion:done", to_step="security_review",
                                       when=("label:security",)),
                    WorkflowTransition(from_step="develop", trigger="completion:done", to_step="done"),
                    WorkflowTransition(from_step="security_review", trigger="completion:approve", to_step="done"),
                ),
                gates=(), fallback=None, source_path=Path("label-route.toml"))
            task = Task(id="task-label", sprint_id=sprint.id, project_id=project.id, title="T", status="todo",
                        acceptance_criteria="- Works", labels=[], created_at=now_text())
            store.save_task(task)
            visited: list[str] = []

            def answer(**kwargs):
                visited.append(kwargs["workflow_step"])
                if kwargs["workflow_step"] == "develop":
                    Mutations(store, via="api", actor="alice").edit_task(store.get_task(task.id),
                                                                        {"labels": ["security"]})
                    return AgentExecutionResult(outcome="done", detail="done", status="completed")
                return AgentExecutionResult(outcome="approve", detail="ok", status="completed")

            run_leased(ForemanOrchestrator(store, roles=defs.roles, workflows={"label-route": wf}),
                       project, wf, task, answer)
            assert "security_review" in visited, f"visited {visited}"
        finally:
            store.close()


class TestACrashBeforeTheStepIsResumedAtThatStep:
    def test_guard_the_next_pass_runs_the_step_with_its_text(self, tmp_path: Path, database: str) -> None:
        store, project, sprint, _ = make_store_project(tmp_path, database)
        try:
            defs = project_definitions(store, project.id)
            wf = defs.workflows["development"]
            task = resumed(sprint, project, "review")
            store.save_task(task)
            orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
            try:
                with patch("foreman.engine.workflow_runner.base.hold_of", side_effect=RuntimeError("crash")):
                    run_leased(orch, project, wf, task, lambda **_: None)
            except RuntimeError:
                pass
            orch.leases.release(store.get_task(task.id), project)
            fresh = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
            fresh.recovery.recover_orphaned_tasks(project.id)
            seen: list[dict] = []

            def answer(**kwargs):
                seen.append(kwargs)
                return AgentExecutionResult(outcome="approve", detail="ok", status="completed")

            run_leased(fresh, project, wf, store.get_task(task.id), answer)
            assert seen[0]["workflow_step"] == "review"
            assert CARRIED in (seen[0].get("carried_output") or "") or CARRIED in seen[0]["prompt"]
        finally:
            store.close()


class TestARetryAfterAnAnswerFallsBackToTheWholeTask:
    def test_guard_a_refused_session_on_the_retry_after_an_answer_is_given_the_task(self, tmp_path: Path, database: str) -> None:
        from dataclasses import replace

        store, project, sprint, _ = make_store_project(tmp_path, database)
        try:
            defs = project_definitions(store, project.id)
            developer = defs.roles["developer"]
            roles = {**defs.roles, "developer": replace(developer, agent=replace(developer.agent,
                                                                                 session_persistence=True))}
            one = WorkflowDefinition(id="one", name="One", methodology="development",
                                     steps=(WorkflowStep(id="develop", role="developer"),), transitions=(),
                                     gates=(), fallback=None, source_path=Path("one.toml"))
            task = Task(id="task-asks", sprint_id=sprint.id, project_id=project.id,
                        title="A TASK TITLE ONLY THE WHOLE PROMPT HAS", status="todo",
                        acceptance_criteria="- Works", created_at=now_text())
            store.save_task(task)
            question = {"question": "Which store?", "options": ["A", "B"], "recommendation": {"option": 1, "why": "w"}}
            run_leased(ForemanOrchestrator(store, roles=roles, workflows={"one": one}), project, one, task,
                       lambda **_: AgentExecutionResult(outcome="ask", detail="?", status="completed",
                                                        session_id="s-1",
                                                        record={"kind": "question", "fields": question}))
            Mutations(store, via="cli", actor="alice").answer_question(store.get_task(task.id), option=1)
            calls: list[dict] = []

            def answer(**kwargs):
                calls.append(kwargs)
                if len(calls) == 1:
                    return AgentExecutionResult(outcome="error", status="completed", session_id="s-1",
                                                detail=f"Missing completion marker `{developer.completion.marker}`.")
                return AgentExecutionResult(outcome="done", detail="Finished", status="completed", session_id="s-2")

            run_leased(ForemanOrchestrator(store, roles=roles, workflows={"one": one}), project, one,
                       store.get_task(task.id), answer)
            assert len(calls) == 2
            assert calls[0]["session_id"] == "s-1" and "A TASK TITLE" not in calls[0]["prompt"]
            assert "A TASK TITLE ONLY THE WHOLE PROMPT HAS" in (calls[1]["fallback_prompt"] or "")
        finally:
            store.close()


# --- a block by a project limit, or for lack of a model, at a human gate step ---------------------

import pytest

from foreman.history.blocks import blocked_kind
from datetime import datetime, timezone

from foreman.services.workspace import WorkspaceReader

#: The merge gate waits for a person, as a project that asks for one does.
HUMAN = {"merge_approval": "human"}

LIMITS = {
    "task cost": ({"cost_limit_per_task_usd": 1.0}, {"cost_limit_per_task_usd": 100.0}, "Task cost"),
    "sprint cost": ({"cost_limit_per_sprint_usd": 1.0}, {"cost_limit_per_sprint_usd": 100.0}, "Sprint cost"),
    "task time": ({"time_limit_per_task_ms": 500}, {"time_limit_per_task_ms": 10_000_000}, "Task time"),
    "step visits": ({"max_step_visits": 1}, {"max_step_visits": 50}, "visited"),
}


def a_prior_run(store, task, project) -> None:
    store.save_run(Run(id="run-prior", task_id=task.id, project_id=project.id, role_id="developer",
                       workflow_step="develop", status="completed", outcome="done", agent_backend="claude_code",
                       cost_usd=5.0, duration_ms=100_000, created_at=now_text()))


def needs_you_kinds(store) -> list[str]:
    return [item["kind"] for item in WorkspaceReader(store, now=datetime.now(timezone.utc)).needs_you(project_id=None, limit=20, offset=0)["items"]]


def after_the_gate_decides(store, project, defs, wf, task_id, *, limit_raised) -> None:
    """Unblock, run again, and see the gate ask a person, as it would have."""

    blocked = store.get_task(task_id)
    assert blocked_kind(blocked, store) == "engine"
    assert needs_you_kinds(store) == ["unblock"]
    project.settings = {**project.settings, **limit_raised}
    store.save_project(project)
    unblocked = Mutations(store, via="cli", actor="alice").unblock_task(blocked)
    assert unblocked.status == "todo"
    assert unblocked.workflow_current_step == "merge_approval"
    orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
    run_leased(orch, project, wf, store.get_task(task_id), lambda **_: pytest.fail("the gate runs no agent"))
    waiting = store.get_task(task_id)
    assert waiting.status == "blocked" and waiting.workflow_current_step == "merge_approval"
    assert blocked_kind(waiting, store) == "gate"
    assert needs_you_kinds(store) == ["approve_merge"]


class TestEachLimitAtAGateStepIsAnEngineBlock:
    @pytest.mark.parametrize("name", sorted(LIMITS))
    def test_a_resumed_task_over_the_limit_is_unblocked_and_the_gate_then_decides(self, tmp_path, database: str, name) -> None:
        reached, raised, words = LIMITS[name]
        store, project, sprint, _ = make_store_project(tmp_path, database, settings={**reached, **HUMAN})
        try:
            defs = project_definitions(store, project.id)
            wf = defs.workflows["development"]
            task = resumed(sprint, project, "merge_approval")
            task.step_visit_counts = {"merge_approval": 1}
            store.save_task(task)
            a_prior_run(store, task, project)
            orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
            run_leased(orch, project, wf, task, lambda **_: pytest.fail("no agent runs"))
            assert store.get_task(task.id).status == "blocked"
            assert words in store.get_task(task.id).blocked_reason
            after_the_gate_decides(store, project, defs, wf, task.id, limit_raised=raised)
        finally:
            store.close()

    @pytest.mark.parametrize("name", ["task cost", "sprint cost", "task time"])
    def test_a_review_whose_cost_crosses_the_limit_just_before_the_gate(self, tmp_path, database: str, name) -> None:
        reached, raised, words = LIMITS[name]
        store, project, sprint, _ = make_store_project(tmp_path, database, settings={**reached, **HUMAN})
        try:
            defs = project_definitions(store, project.id)
            wf = defs.workflows["development"]
            task = resumed(sprint, project, "review")
            store.save_task(task)
            orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
            steps: list[str] = []

            def answer(**kwargs):
                steps.append(kwargs["workflow_step"])
                return AgentExecutionResult(outcome="approve", detail="ok", status="completed",
                                            cost_usd=5.0, duration_ms=100_000)

            run_leased(orch, project, wf, task, answer)
            assert steps == ["review"]
            blocked = store.get_task(task.id)
            assert blocked.status == "blocked" and blocked.workflow_current_step == "merge_approval"
            assert words in blocked.blocked_reason
            after_the_gate_decides(store, project, defs, wf, task.id, limit_raised=raised)
        finally:
            store.close()

    def test_a_visit_limit_reached_by_the_route_into_the_gate_in_one_pass(self, tmp_path, database: str) -> None:
        store, project, sprint, _ = make_store_project(tmp_path, database, settings={"max_step_visits": 1, **HUMAN})
        try:
            defs = project_definitions(store, project.id)
            wf = defs.workflows["development"]
            task = resumed(sprint, project, "review")
            task.step_visit_counts = {"merge_approval": 1}
            store.save_task(task)
            run_leased(ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows), project, wf, task,
                       lambda **_: AgentExecutionResult(outcome="approve", detail="ok", status="completed"))
            assert "visited" in store.get_task(task.id).blocked_reason
            after_the_gate_decides(store, project, defs, wf, task.id, limit_raised={"max_step_visits": 50})
        finally:
            store.close()

    def test_models_exhausted_at_a_gate_step_is_an_engine_block_too(self, tmp_path, database: str) -> None:
        store, project, sprint, _ = make_store_project(tmp_path, database, settings=HUMAN)
        try:
            defs = project_definitions(store, project.id)
            wf = defs.workflows["development"]
            task = resumed(sprint, project, "merge_approval")
            store.save_task(task)
            orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
            orch.runner._block_at_step(
                task, "merge_approval", detail="Develop failed twice on model-B, the last of its models.",
                event_type="workflow.models_exhausted", payload={"step": "merge_approval"},
                attention_trigger="models_exhausted")
            after_the_gate_decides(store, project, defs, wf, task.id, limit_raised={})
        finally:
            store.close()

    def test_a_block_at_a_gate_that_is_no_limit_stays_a_gate(self, tmp_path, database: str) -> None:
        store, project, sprint, _ = make_store_project(tmp_path, database, settings=HUMAN)
        try:
            defs = project_definitions(store, project.id)
            wf = defs.workflows["development"]
            task = resumed(sprint, project, "merge_approval")
            store.save_task(task)
            run_leased(ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows), project, wf, task,
                       lambda **_: pytest.fail("the gate runs no agent"))
            assert blocked_kind(store.get_task(task.id), store) == "gate"
        finally:
            store.close()
