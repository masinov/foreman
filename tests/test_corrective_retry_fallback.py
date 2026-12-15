"""A corrective retry that resumes a session has the whole prompt to fall back on (FOR-151)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from foreman.definitions.layers import project_definitions
from foreman.definitions.workflows import WorkflowDefinition, WorkflowStep
from foreman.domain.models import Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult

from resume_support import make_store_project, now_text


def test_corrective_retry_provides_full_fallback_prompt_when_session_cannot_resume(tmp_path: Path, database: str) -> None:
    """If a corrective retry attempts to resume a session and the backend drops/refuses it,
    execute_guarded must receive a full fallback_prompt, not None."""
    store, project, sprint, repo = make_store_project(tmp_path, database)
    try:
        defs = project_definitions(store, project.id)
        dev_role = defs.roles["developer"]
        task = Task(
            id="task-retry",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Retry fallback test",
            status="todo",
            acceptance_criteria="- Works",
            created_at=now_text(),
        )
        store.save_task(task)

        captured_calls: list[dict] = []

        def fake_execute_guarded(**kwargs):
            captured_calls.append(dict(kwargs))
            if len(captured_calls) == 1:
                # First attempt breaks output contract (missing marker) with a session_id.
                return AgentExecutionResult(
                    outcome="error",
                    detail=f"Missing completion marker `{dev_role.completion.marker.strip()}`.",
                    status="completed",
                    session_id="sess-123",
                    events=(),
                )
            return AgentExecutionResult(
                outcome="done",
                detail="Finished",
                status="completed",
                session_id="sess-456",
                events=(),
            )

        orch = ForemanOrchestrator(store, roles=defs.roles, workflows=defs.workflows)
        token = orch.leases.acquire(task, project)
        assert token is not None
        with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_execute_guarded):
            # Stop after develop step completes by making a 1-step workflow.
            one_step = WorkflowDefinition(
                id="one",
                name="One",
                methodology="development",
                steps=(WorkflowStep(id="develop", role="developer"),),
                transitions=(),
                gates=(),
                fallback=None,
                source_path=Path("one.toml"),
            )
            orch.definitions.replace(defs.roles, {**defs.workflows, "one": one_step})
            project.workflow_id = "one"  # the task's first step pins it (ADR-0053)
            store.save_project(project)
            orch.run_task(project, task)

        assert len(captured_calls) == 2
        retry_call = captured_calls[1]
        assert retry_call["session_id"] == "sess-123"
        assert retry_call["fallback_prompt"] is not None, (
            "corrective retry passed fallback_prompt=None; a dropped session loses the full prompt"
        )
        assert "Retry fallback test" in retry_call["fallback_prompt"]
    finally:
        store.close()
