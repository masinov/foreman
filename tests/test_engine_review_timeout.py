"""A review the time limit stopped changed nothing: Unblock runs it again, not develop (FOR-134)."""

from __future__ import annotations

from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations.tasks import TaskMutations
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

TIMED_OUT = AgentExecutionResult(
    outcome="error", status="timeout", detail="Run exceeded time limit.", failure_type="gate"
)


class ReviewTimeLimitTests(OrchestratorTestCase):
    def _start(self, *, max_step_visits: int | None = None):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, _, task = self.seed_project(store, repo_path=repo_path, test_command="test -f ready.txt")
        project.settings["completion_guard_enabled"] = False
        if max_step_visits is not None:
            project.settings["max_step_visits"] = max_step_visits
        store.save_project(project)
        self.repo_path = repo_path
        return store, project, task

    def _develop(self, *, task, prompt, carried_output):
        tree = self.work_dir(task, self.repo_path)
        self.write_text(tree / "ready.txt", "x\n")
        self.commit_all(tree, "feat: work")
        return AgentExecutionResult(outcome="done", detail="Done.")

    def _run(self, store, project, handlers):
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(
            store, roles=self.roles, workflows=self.workflows, agent_executor=executor
        ).run_project(project.id)

    @staticmethod
    def _steps(store, task, role_id):
        return [r for r in store.list_runs(task_id=task.id) if r.role_id == role_id]

    def test_unblocking_a_timed_out_review_runs_the_review_and_not_develop_again(self) -> None:
        store, project, task = self._start()
        self._run(
            store,
            project,
            {
                ("developer", 1): self._develop,
                ("code_reviewer", 1): lambda **_: TIMED_OUT,
            },
        )
        blocked = store.get_task(task.id)
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.blocked_reason, "Run exceeded time limit.")
        self.assertEqual(blocked.workflow_current_step, "review")
        self.assertIn("workflow.step_timed_out", [e.event_type for e in store.list_events(task_id=task.id)])

        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual(resumed.status, "todo")
        self.assertEqual(resumed.workflow_current_step, "review")

        self._run(
            store,
            project,
            {("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")},
        )
        self.assertEqual(len(self._steps(store, task, "developer")), 1)
        self.assertEqual(len(self._steps(store, task, "_builtin:run_tests")), 1)
        self.assertEqual(len(self._steps(store, task, "code_reviewer")), 2)

    def test_a_review_that_keeps_timing_out_is_capped_by_the_visit_limit(self) -> None:
        store, project, task = self._start(max_step_visits=2)
        self._run(
            store,
            project,
            {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: TIMED_OUT},
        )
        TaskMutations(store, via="cli").unblock_task(store.get_task(task.id))
        self._run(store, project, {("code_reviewer", 1): lambda **_: TIMED_OUT})
        self.assertEqual(store.get_task(task.id).workflow_current_step, "review")
        TaskMutations(store, via="cli").unblock_task(store.get_task(task.id))
        self._run(store, project, {("code_reviewer", 1): lambda **_: TIMED_OUT})
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "blocked")
        self.assertIn("Stuck in a loop", stored.blocked_reason)
        self.assertEqual(len(self._steps(store, task, "code_reviewer")), 2)
        self.assertEqual(len(self._steps(store, task, "developer")), 1)

    def test_a_developer_the_time_limit_stopped_still_starts_over(self) -> None:
        store, project, task = self._start()
        self._run(store, project, {("developer", 1): lambda **_: TIMED_OUT})
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "blocked")
        self.assertIsNone(stored.workflow_current_step)
        self.assertNotIn("workflow.step_timed_out", [e.event_type for e in store.list_events(task_id=task.id)])
