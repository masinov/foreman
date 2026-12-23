"""A task whose branch another task's merge carried finishes (FOR-F2).

When task B merges task A's branch into its own and B is merged first,
every commit of A is on the default branch before A's merge step runs. The
work is delivered: A's merge step records the merge that carried it and the
task finishes, instead of being brought up to date into a branch with no
file changes and blocked for it.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from foreman.engine.builtins.merge import carried_merge_on_record
from foreman.engine.errors import TaskExecutionError
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.engine.workflow_runner import WorkflowRunner
from foreman.mutations import MutationError, Mutations
from foreman.repo.git import carried_by_merge, merge_of
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, RepoTestCase, ScriptedAgentExecutor, reviewed


class CarriedByMergeTests(RepoTestCase):
    """Which branches ``carried_by_merge`` finds delivered, and by which merge."""

    def setUp(self) -> None:
        self.repo, _ = self.create_workspace()
        self.initialize_repo(self.repo)

    def _sha(self, rev: str) -> str:
        return self.git(self.repo, "rev-parse", rev).stdout.strip()

    def _commit_on(self, branch: str, name: str, *, start: str | None = None) -> str:
        self.git(self.repo, "checkout", *(("-b", branch, start) if start else (branch,)))
        self.write_text(self.repo / name, f"{name}\n")
        self.commit_all(self.repo, f"feat: {name}")
        self.git(self.repo, "checkout", "main")
        return self._sha(branch)

    def _merge_into(self, target: str, source: str, message: str) -> str:
        self.git(self.repo, "checkout", target)
        self.git(self.repo, "merge", "--no-ff", "-m", message, source)
        self.git(self.repo, "checkout", "main")
        return self._sha(target)

    def _carry_a_through_b(self) -> tuple[str, str]:
        work = self._commit_on("task-a", "a.txt", start="main")
        self._commit_on("task-b", "b.txt", start="main")
        self._merge_into("task-b", "task-a", "Merge task-a into task-b")
        merge = self._merge_into("main", "task-b", "Merge FOR-2: task b")
        return work, merge

    def test_a_branch_merged_through_another_is_carried_by_that_merge(self) -> None:
        work, merge = self._carry_a_through_b()
        carried = carried_by_merge(self.repo, "task-a", "main")
        self.assertIsNotNone(carried)
        self.assertEqual(carried.merge_sha, merge)
        self.assertEqual(carried.work_sha, work)
        self.assertEqual(carried.target_before, self._sha(f"{merge}^1"))
        self.assertEqual(carried.subject, "Merge FOR-2: task b")

    def test_the_carrying_merge_is_found_after_later_merges(self) -> None:
        _, merge = self._carry_a_through_b()
        self._commit_on("task-c", "c.txt", start="main")
        self._merge_into("main", "task-c", "Merge FOR-3: task c")
        self.assertEqual(carried_by_merge(self.repo, "task-a", "main").merge_sha, merge)

    def test_a_branch_brought_up_to_date_after_it_was_carried_is_still_carried(self) -> None:
        # What the merge step used to do: merge the default branch into the
        # task's branch, which left it with no file changes.
        work, merge = self._carry_a_through_b()
        self._merge_into("task-a", "main", "Merge main into task-a")
        carried = carried_by_merge(self.repo, "task-a", "main")
        self.assertIsNotNone(carried)
        self.assertEqual((carried.merge_sha, carried.work_sha), (merge, work))

    def test_a_branch_whose_carrying_merge_was_reverted_is_not_carried(self) -> None:
        _, merge = self._carry_a_through_b()
        self.git(self.repo, "revert", "--no-edit", "-m", "1", merge)
        self.assertIsNone(carried_by_merge(self.repo, "task-a", "main"))

    def test_a_revert_that_was_itself_reverted_leaves_the_branch_carried(self) -> None:
        _, merge = self._carry_a_through_b()
        self.git(self.repo, "revert", "--no-edit", "-m", "1", merge)
        self.git(self.repo, "revert", "--no-edit", "HEAD")
        carried = carried_by_merge(self.repo, "task-a", "main")
        self.assertIsNotNone(carried)
        self.assertEqual(carried.merge_sha, merge)

    def test_a_branch_with_work_left_to_merge_is_not_carried(self) -> None:
        self._carry_a_through_b()
        self._commit_on("task-a", "more.txt")
        self.assertIsNone(carried_by_merge(self.repo, "task-a", "main"))

    def test_a_branch_never_merged_is_not_carried(self) -> None:
        self._commit_on("task-a", "a.txt", start="main")
        self.assertIsNone(carried_by_merge(self.repo, "task-a", "main"))

    def test_a_branch_with_no_work_of_its_own_is_not_carried(self) -> None:
        self.git(self.repo, "branch", "task-a", "main")
        self._commit_on("task-c", "c.txt", start="main")
        self._merge_into("main", "task-c", "Merge FOR-3: task c")
        self.assertIsNone(carried_by_merge(self.repo, "task-a", "main"))
        # Nor once brought up to date: the update is not work.
        self._merge_into("task-a", "main", "Merge main into task-a")
        self.assertIsNone(carried_by_merge(self.repo, "task-a", "main"))

    def test_an_update_that_changed_a_file_is_work_left_to_merge(self) -> None:
        self._carry_a_through_b()
        self.git(self.repo, "checkout", "task-a")
        self.git(self.repo, "merge", "--no-ff", "--no-commit", "main")
        self.write_text(self.repo / "b.txt", "changed in the merge\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-m", "Merge main into task-a, changing b")
        self.git(self.repo, "checkout", "main")
        self.assertIsNone(carried_by_merge(self.repo, "task-a", "main"))

    def test_a_branch_fast_forwarded_onto_the_default_branch_is_not_carried(self) -> None:
        self._commit_on("task-a", "a.txt", start="main")
        self.git(self.repo, "merge", "--ff-only", "task-a")
        self.assertIsNone(carried_by_merge(self.repo, "task-a", "main"))

    def test_merge_of_finds_the_merge_of_a_head_itself_not_one_that_carried_it(self) -> None:
        work, carrying = self._carry_a_through_b()
        # task-a's head came in through task-b's merge: no merge of it itself.
        self.assertIsNone(merge_of(self.repo, work, "main"))
        # task-b's head is the carrying merge's second parent.
        found = merge_of(self.repo, self._sha(f"{carrying}^2"), "main")
        self.assertEqual(
            (found.merge_sha, found.target_before, found.subject),
            (carrying, self._sha(f"{carrying}^1"), "Merge FOR-2: task b"),
        )

    def test_merge_of_ignores_a_merge_reverted_since(self) -> None:
        head = self._commit_on("task-c", "c.txt", start="main")
        merge = self._merge_into("main", "task-c", "Merge FOR-3: task c")
        self.assertEqual(merge_of(self.repo, head, "main").merge_sha, merge)
        self.git(self.repo, "revert", "--no-edit", "-m", "1", merge)
        self.assertIsNone(merge_of(self.repo, head, "main"))


class CarriedTaskFinishesTests(OrchestratorTestCase):
    """The engine finishes a task another task's merge carried, naming that merge."""

    def _carry_through_another_branch(self, repo_path: Path, branch: str) -> str:
        """Another task merges ``branch`` into its own and is merged first; its merge commit."""

        other = Path(repo_path).parent / "other"
        self.git(repo_path, "worktree", "add", "-b", "task-b", str(other), "main")
        self.git(other, "merge", "--no-ff", "-m", "Merge task a into task b", branch)
        self.write_text(other / "b.txt", "b\n")
        self.commit_all(other, "feat: b")
        self.git(repo_path, "merge", "--no-ff", "-m", "Merge FOR-2: task b", "task-b")
        return self.git(repo_path, "rev-parse", "HEAD").stdout.strip()

    def test_a_task_carried_by_another_tasks_merge_finishes(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, _, task = self.seed_project(store, repo_path=repo_path, test_command="test -f a.txt")
        project.settings["completion_guard_enabled"] = True
        project.settings["merge_approval"] = "human"
        store.save_project(project)

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, repo_path)
            self.write_text(tree / "a.txt", "a\n")
            self.commit_all(tree, "feat: a")
            return AgentExecutionResult(outcome="done", detail="Done.")

        approve = AgentExecutionResult(outcome="approve", detail=reviewed("Approved."))
        orchestrator = ForemanOrchestrator(
            store,
            roles=self.roles,
            workflows=self.workflows,
            agent_executor=ScriptedAgentExecutor(
                {
                    ("developer", 1): develop,
                    ("code_reviewer", 1): lambda **_: approve,
                    ("code_reviewer", 2): lambda **_: approve,
                }
            ),
        )
        orchestrator.run_project(project.id)
        waiting = store.get_task(task.id)
        self.assertEqual((waiting.status, waiting.workflow_current_step), ("blocked", "merge_approval"))

        # While the task waits for its approval, another task's merge carries its work.
        carried = self._carry_through_another_branch(repo_path, waiting.branch_name)
        orchestrator.resume_human_gate(task.id, outcome="approve", defer=True)
        orchestrator.run_project(project.id)
        if store.get_task(task.id).workflow_current_step == "merge_approval":
            # Before the fix: brought up to date, reviewed again and back at
            # the gate; approved, it blocked for having no file changes.
            orchestrator.resume_human_gate(task.id, outcome="approve", defer=True)
            orchestrator.run_project(project.id)

        finished = store.get_task(task.id)
        self.assertEqual(finished.status, "done", finished.blocked_reason)
        self.assertIsNone(finished.blocked_reason)
        runs = store.list_runs(task_id=task.id)
        self.assertEqual(len([r for r in runs if r.role_id == "code_reviewer"]), 1)
        merges = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"]
        self.assertEqual(len(merges), 1)
        self.assertEqual(merges[0].payload["sha"], carried)
        self.assertEqual(merges[0].payload["carried_by"], carried)
        self.assertEqual(merges[0].payload["carried_by_subject"], "Merge FOR-2: task b")
        self.assertEqual([c["subject"] for c in merges[0].payload["commits"]], ["feat: a"])
        # The files named are the task's own, not the carrying task's (b.txt).
        self.assertEqual([c["path"] for c in merges[0].payload["changes"]["files"]], ["a.txt"])
        # Nothing was merged for it: the default branch is where the other task left it.
        self.assertEqual(self.git(repo_path, "rev-parse", "main").stdout.strip(), carried)

    # The engine stops after the carried task's ``engine.merge`` and before its move (FOR-F322).

    def _stopped_after_the_record(self):
        """A task at its merge step, its carrying merge on record and its move not made."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, _, task = self.seed_project(store, repo_path=repo_path, test_command="test -f a.txt")
        project.settings["completion_guard_enabled"] = True
        project.settings["merge_approval"] = "human"
        store.save_project(project)

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, repo_path)
            if not (tree / "a.txt").exists():
                self.write_text(tree / "a.txt", "a\n")
                self.commit_all(tree, "feat: a")
            return AgentExecutionResult(outcome="done", detail="Done.")

        approve = AgentExecutionResult(outcome="approve", detail=reviewed("Approved."))
        steps = {("developer", n): develop for n in (1, 2)}
        steps.update({("code_reviewer", n): lambda **_: approve for n in (1, 2, 3)})
        orchestrator = ForemanOrchestrator(
            store,
            roles=self.roles,
            workflows=self.workflows,
            agent_executor=ScriptedAgentExecutor(steps),
        )
        orchestrator.run_project(project.id)
        waiting = store.get_task(task.id)
        carried = self._carry_through_another_branch(repo_path, waiting.branch_name)
        orchestrator.resume_human_gate(task.id, outcome="approve", defer=True)

        real = WorkflowRunner._record_step_completed

        def stop_after_merge(runner, run, project_, task_, step_def, current, *args, **kwargs):
            if current == "merge":
                raise RuntimeError("the engine stopped after the merge was recorded")
            return real(runner, run, project_, task_, step_def, current, *args, **kwargs)

        with mock.patch.object(WorkflowRunner, "_record_step_completed", stop_after_merge):
            with self.assertRaises(TaskExecutionError):
                orchestrator.run_project(project.id)
        stopped = store.get_task(task.id)
        # The engine that stopped is gone: its lease with it.
        orchestrator.leases.release(stopped, project)
        self.assertEqual((stopped.status, stopped.workflow_current_step), ("in_progress", "merge"))
        self.assertEqual([m.payload["carried_by"] for m in self._merges(store, task.id)], [carried])
        return repo_path, store, project, stopped, orchestrator

    def _merges(self, store: ForemanStore, task_id: str) -> list:
        return [e for e in store.list_events(task_id=task_id) if e.event_type == "engine.merge"]

    def _head(self, repo_path: Path, branch: str) -> str:
        return self.git(repo_path, "rev-parse", f"refs/heads/{branch}").stdout.strip()

    def test_the_step_run_again_finishes_on_the_recorded_merge(self) -> None:
        repo_path, store, project, stopped, orchestrator = self._stopped_after_the_record()
        head = self._head(repo_path, stopped.branch_name)
        main = self._head(repo_path, "main")
        steps_before = [r.workflow_step for r in store.list_runs(task_id=stopped.id)]

        orchestrator.recovery.recover_orphaned_tasks(project.id)
        orchestrator.run_project(project.id)

        finished = store.get_task(stopped.id)
        self.assertEqual(finished.status, "done", finished.blocked_reason)
        self.assertEqual(len(self._merges(store, stopped.id)), 1)
        self.assertEqual(len([f for f in store.facts(stopped.id) if f.name == "merge.landed"]), 1)
        moves = [(m.outcome, m.to_step) for m in store.transitions(stopped.id) if m.from_step == "merge"]
        self.assertEqual(moves, [("success", "done")])
        # The branch was not updated, tested or reviewed again, and nothing was merged.
        steps = [r.workflow_step for r in store.list_runs(task_id=stopped.id)]
        for step in ("develop", "test", "review"):
            self.assertEqual(steps.count(step), steps_before.count(step), step)
        self.assertEqual(self._head(repo_path, stopped.branch_name), head)
        self.assertEqual(self._head(repo_path, "main"), main)

    def test_a_branch_with_new_work_is_not_finished_on_the_recorded_merge(self) -> None:
        _, store, project, stopped, _ = self._stopped_after_the_record()
        self.assertIsNotNone(carried_merge_on_record(store, project, stopped))
        tree = Path(stopped.worktree_path)
        self.write_text(tree / "more.txt", "more\n")
        self.commit_all(tree, "feat: more")
        self.assertIsNone(carried_merge_on_record(store, project, stopped))

    def test_a_carried_merge_of_an_earlier_life_is_not_this_steps_result(self) -> None:
        repo_path, store, project, stopped, orchestrator = self._stopped_after_the_record()
        mutations = Mutations(store, via="cli", actor="olga")
        mutations.cancel_task(stopped)
        cancelled = store.get_task(stopped.id)
        with self.assertRaises(MutationError):
            mutations.reopen_task(cancelled)
        # A task with a merge on record was reopened by versions before
        # ADR-0053, and its history is still there.
        with mock.patch.object(Mutations, "_refuse_reopening_merged"):
            reopened = mutations.reopen_task(store.get_task(stopped.id))
        # The branch and the merge that carried it are as they were.
        self.assertIsNotNone(carried_by_merge(repo_path, reopened.branch_name, "main"))
        self.assertIsNone(carried_merge_on_record(store, project, reopened))

        orchestrator.run_project(project.id)
        for _ in range(2):
            if store.get_task(stopped.id).workflow_current_step == "merge_approval":
                orchestrator.resume_human_gate(stopped.id, outcome="approve", defer=True)
                orchestrator.run_project(project.id)
        # It goes on to the guards, which say there is nothing to merge.
        ended = store.get_task(stopped.id)
        self.assertEqual(ended.status, "blocked")
        self.assertIn("no file changes", ended.blocked_reason)
        self.assertEqual(len(self._merges(store, stopped.id)), 1)


class OwnEarlierMergeTests(RepoTestCase):
    """A task's own recorded merge does not carry it (a task merged once and opened again)."""

    def test_a_merge_the_task_has_on_record_is_not_a_carrying_merge(self) -> None:
        from types import SimpleNamespace

        from foreman.engine.builtins.merge import _is_recorded_merge

        store = SimpleNamespace(task_merges=lambda project_id, key: [SimpleNamespace(sha="abc")])
        project, task = SimpleNamespace(id="p"), SimpleNamespace(task_key="FOR-1")
        self.assertTrue(_is_recorded_merge(store, project, task, "abc"))
        self.assertFalse(_is_recorded_merge(store, project, task, "def"))
        self.assertFalse(_is_recorded_merge(None, project, task, "abc"))
