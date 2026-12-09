"""A step lost to the infrastructure keeps its place: Unblock runs it again, and no step before it."""

from __future__ import annotations

from unittest import mock

from foreman.engine import commands
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations.tasks import TaskMutations
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

LOST = AgentExecutionResult(
    outcome="error",
    status="failed",
    detail="The worker box stopped answering while it ran this step.",
    failure_type="infrastructure",
)
WRONG = AgentExecutionResult(outcome="error", status="failed", detail="The agent gave no result.")


class StepLostTests(OrchestratorTestCase):
    def _start(self):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, _, task = self.seed_project(store, repo_path=repo_path, test_command="test -f ready.txt")
        project.settings["completion_guard_enabled"] = False
        store.save_project(project)
        self.repo_path = repo_path
        return store, project, task

    def _develop(self, *, task, prompt, carried_output):
        tree = self.work_dir(task, self.repo_path)
        self.write_text(tree / "ready.txt", "x\n")
        self.commit_all(tree, "feat: work")
        return AgentExecutionResult(outcome="done", detail="Done.")

    def _run(self, store, project, handlers):
        ForemanOrchestrator(
            store,
            roles=self.roles,
            workflows=self.workflows,
            agent_executor=ScriptedAgentExecutor(handlers),
        ).run_project(project.id)

    @staticmethod
    def _steps(store, task, role_id):
        return [r for r in store.list_runs(task_id=task.id) if r.role_id == role_id]

    @staticmethod
    def _kinds(store, task):
        return [e.event_type for e in store.list_events(task_id=task.id)]

    def test_unblocking_a_task_whose_review_was_lost_runs_the_review_and_nothing_before_it(self) -> None:
        store, project, task = self._start()
        self._run(
            store, project, {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: LOST}
        )
        blocked = store.get_task(task.id)
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.workflow_current_step, "review")
        self.assertIn("workflow.step_lost", self._kinds(store, task))

        TaskMutations(store, via="cli").unblock_task(blocked)
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", "review"))

        self._run(
            store,
            project,
            {("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")},
        )
        self.assertEqual(len(self._steps(store, task, "developer")), 1)
        self.assertEqual(len(self._steps(store, task, "_builtin:run_tests")), 1)
        self.assertEqual(len(self._steps(store, task, "code_reviewer")), 2)

    def test_a_lost_first_step_is_parked_too(self) -> None:
        store, project, task = self._start()
        self._run(store, project, {("developer", 1): lambda **_: LOST})
        blocked = store.get_task(task.id)
        self.assertEqual((blocked.status, blocked.workflow_current_step), ("blocked", "develop"))
        self.assertIn("workflow.step_lost", self._kinds(store, task))

    def test_a_step_that_failed_at_its_own_work_still_starts_over(self) -> None:
        store, project, task = self._start()
        self._run(
            store, project, {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: WRONG}
        )
        blocked = store.get_task(task.id)
        self.assertEqual(blocked.status, "blocked")
        self.assertIsNone(blocked.workflow_current_step)
        self.assertNotIn("workflow.step_lost", self._kinds(store, task))

    def test_a_project_with_no_test_command_waits_for_a_person_and_goes_on_from_the_test_step(self) -> None:
        # FOR-236: this was a test failure, sent back to the developer, who
        # cannot set a project setting: develop and test until the visit limit.
        store, project, task = self._start()
        project.settings["test_command"] = ""
        store.save_project(project)
        self._run(store, project, {("developer", 1): self._develop})
        blocked = store.get_task(task.id)
        self.assertEqual((blocked.status, blocked.workflow_current_step), ("blocked", "test"))
        self.assertIn(
            f"`foreman config {project.id} --set test_command=...`", blocked.blocked_reason
        )
        self.assertEqual(len(self._steps(store, task, "developer")), 1)
        self.assertEqual([r.outcome for r in self._steps(store, task, "_builtin:run_tests")], ["blocked"])

        project = store.get_project(project.id)
        project.settings["test_command"] = "test -f ready.txt"
        store.save_project(project)
        TaskMutations(store, via="cli").unblock_task(store.get_task(task.id))
        self._run(
            store,
            project,
            {("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")},
        )
        self.assertEqual(len(self._steps(store, task, "developer")), 1)
        self.assertEqual(len(self._steps(store, task, "_builtin:run_tests")), 2)
        self.assertEqual(store.get_task(task.id).status, "done")

    def test_tests_no_worker_could_run_are_run_again_on_unblock_without_developing_again(self) -> None:
        store, project, task = self._start()
        project.settings["tests_run_on"] = "worker"
        store.save_project(project)

        class _NoWorker:
            """Stands for the place a worker is: the command is sent and no result comes back."""

            def __init__(self, *args, **kwargs) -> None:
                pass

            def start(self, request):
                return request

            def follow(self, handle):
                yield commands.CommandEnd(on="worker", problem="it stopped answering.")

            def cancel(self, handle) -> None:
                pass

        with mock.patch("foreman.engine.builtins.command.WorkerCommands", _NoWorker):
            self._run(store, project, {("developer", 1): self._develop})
        blocked = store.get_task(task.id)
        self.assertEqual((blocked.status, blocked.workflow_current_step), ("blocked", "test"))
        self.assertIn("workflow.step_lost", self._kinds(store, task))

        TaskMutations(store, via="cli").unblock_task(blocked)
        project = store.get_project(project.id)
        project.settings["tests_run_on"] = "engine"
        store.save_project(project)
        self._run(
            store,
            project,
            {("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")},
        )
        self.assertEqual(len(self._steps(store, task, "developer")), 1)
        self.assertEqual(len(self._steps(store, task, "_builtin:run_tests")), 2)
        self.assertEqual(store.get_task(task.id).status, "done")
