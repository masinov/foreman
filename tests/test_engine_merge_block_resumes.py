"""A task the merge step blocked for its trees resumes at the merge (FOR-F3).

The work was developed, tested, reviewed and approved; a dirty worktree is
not a reason to do any of that again. Unblocking runs the merge, and no step
before it.
"""

from __future__ import annotations

import contextlib
import io
from unittest import mock

from foreman.cli import main
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.repo.worktrees import WorktreeManager
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

APPROVE = AgentExecutionResult(outcome="approve", detail="ok")


class MergeBlockResumesTests(OrchestratorTestCase):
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
        self.db_path = db_path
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
    def _runs(store, task, role_id):
        return [r for r in store.list_runs(task_id=task.id) if r.role_id == role_id]

    def _assert_resumes_at_merge(self, store, project, task, clean) -> None:
        blocked = store.get_task(task.id)
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.workflow_current_step, "merge")
        kinds = [e.event_type for e in store.list_events(task_id=task.id)]
        self.assertIn("engine.merge_blocked", kinds)
        self.assertIn("workflow.step_lost", kinds)

        clean()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["task", "unblock", task.id, "--db", str(self.db_path)])
        self.assertEqual(code, 0)
        self.assertIn("Resumes at: merge", out.getvalue())
        self.assertNotIn("Step visits reset", out.getvalue())
        resumed = store.get_task(task.id)
        self.assertEqual((resumed.status, resumed.workflow_current_step), ("todo", "merge"))

        # No developer or reviewer is scripted: one asked for again fails the test.
        self._run(store, project, {})
        self.assertEqual(store.get_task(task.id).status, "done")
        self.assertEqual(len(self._runs(store, task, "developer")), 1)
        self.assertEqual(len(self._runs(store, task, "_builtin:run_tests")), 1)
        self.assertEqual(len(self._runs(store, task, "code_reviewer")), 1)
        self.assertEqual(len(self._runs(store, task, "_builtin:merge")), 2)

    def test_a_merge_blocked_by_the_task_worktree_resumes_at_the_merge(self) -> None:
        store, project, task = self._start()
        stray: list = []

        def review(*, task, prompt, carried_output):
            path = self.work_dir(task, self.repo_path) / "stray.txt"
            self.write_text(path, "left behind\n")
            stray.append(path)
            return APPROVE

        self._run(store, project, {("developer", 1): self._develop, ("code_reviewer", 1): review})
        self._assert_resumes_at_merge(store, project, task, lambda: stray[0].unlink())

    def test_a_merge_blocked_by_a_dirty_integration_worktree_resumes_at_the_merge(self) -> None:
        store, project, task = self._start()
        stray: list = []

        def review(*, task, prompt, carried_output):
            path = WorktreeManager(store.get_project(project.id)).ensure_integration() / "stray.txt"
            self.write_text(path, "left behind\n")
            stray.append(path)
            return APPROVE

        self._run(store, project, {("developer", 1): self._develop, ("code_reviewer", 1): review})
        self._assert_resumes_at_merge(store, project, task, lambda: stray[0].unlink())

    def test_a_merge_whose_integration_worktree_cannot_be_made_resumes_at_the_merge(self) -> None:
        from foreman.repo.worktrees import WorktreeError

        store, project, task = self._start()
        refused = mock.patch.object(
            WorktreeManager,
            "ensure_integration",
            side_effect=WorktreeError("The integration worktree holds an interrupted merge."),
        )
        refused.start()
        self.addCleanup(mock.patch.stopall)
        self._run(
            store,
            project,
            {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: APPROVE},
        )
        self._assert_resumes_at_merge(store, project, task, refused.stop)

    def test_a_merge_refused_because_there_is_nothing_to_merge_still_starts_over(self) -> None:
        from foreman.repo.git import MergePreflightResult

        store, project, task = self._start()
        with mock.patch(
            "foreman.engine.builtins.merge.merge_preflight",
            return_value=MergePreflightResult(
                success=False, detail="The branch has nothing to merge.", reason="no_delta"
            ),
        ):
            self._run(
                store,
                project,
                {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: APPROVE},
            )
        blocked = store.get_task(task.id)
        kinds = [e.event_type for e in store.list_events(task_id=task.id)]
        self.assertEqual(blocked.status, "blocked")
        self.assertIn("engine.merge_blocked", kinds)
        # Running the merge again would block again: unblocking starts the task over.
        self.assertIsNone(blocked.workflow_current_step)
        self.assertNotIn("workflow.step_lost", kinds)

    def test_a_merge_the_completion_guard_refused_still_starts_over(self) -> None:
        store, project, task = self._start()
        project.settings["completion_guard_enabled"] = True
        store.save_project(project)
        # The guard judges the work falls short of its criteria.
        with mock.patch.object(
            BuiltinExecutor,
            "_completion_guard_block_reason",
            return_value="Blocking merge because the criteria are not met.",
        ):
            self._run(
                store,
                project,
                {("developer", 1): self._develop, ("code_reviewer", 1): lambda **_: APPROVE},
            )
        blocked = store.get_task(task.id)
        kinds = [e.event_type for e in store.list_events(task_id=task.id)]
        self.assertEqual(blocked.status, "blocked")
        self.assertIn("engine.completion_guard", kinds)
        self.assertIsNone(blocked.workflow_current_step)
        self.assertNotIn("workflow.step_lost", kinds)
