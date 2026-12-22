"""Task branches: refresh, conflicts, and what may reach the default branch."""

from __future__ import annotations
import subprocess
import time
from dataclasses import replace
from pathlib import Path
import unittest
from foreman.domain.models import Task
from foreman.engine.branch_sync import prepare_task_branch_for_step
from foreman.engine.results import AgentExecutionResult
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.repo.git import current_branch
from foreman.store import ForemanStore

from engine_support import (
    OrchestratorTestCase,
    ScriptedAgentExecutor,
)


class BranchAndMergeTests(OrchestratorTestCase):
    """Task branches: refresh, conflicts, and what may reach the default branch."""

    def test_merge_conflict_resolution_returns_to_develop_and_back_through_review(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "docs" / "sprints" / "current.md", "base\n")
        self.commit_all(repo_path, "docs: add sprint baseline")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["completion_guard_enabled"] = False
            project.settings["merge_approval"] = "human"
            store.save_project(project)
            branch = task.branch_name or "feat/task-1"
            self.git(repo_path, "checkout", "-b", branch)
            self.write_text(
                repo_path / "docs" / "sprints" / "current.md",
                "branch update\n",
            )
            self.write_text(repo_path / "ready.txt", "ready\n")
            self.commit_all(repo_path, "docs: branch updates sprint state")
            self.git(repo_path, "checkout", "main")
            executor = ScriptedAgentExecutor({})

            def developer_one(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                self.assertIsNone(carried_output)
                self.assertIn("Branch: feat/task-1", prompt)
                return AgentExecutionResult(
                    outcome="done",
                    detail="Task docs updated on the branch.",
                )

            def reviewer_one(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task
                self.assertIsNone(carried_output)
                self.assertIn("Task docs updated on the branch.", prompt)
                return AgentExecutionResult(
                    outcome="approve",
                    detail="Approved before merge.",
                )

            def developer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                assert carried_output is not None
                self.assertIn("Merge conflict against 'main'.", carried_output)
                self.assertIn("go back through code review", carried_output)
                self.assertNotIn("refs/foreman/base/", prompt)
                self.assertNotIn("Note from the worker's machine", prompt)
                merge_result = subprocess.run(
                    ["git", "merge", "main"],
                    cwd=self.work_dir(task, repo_path),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(merge_result.returncode, 0)
                self.write_text(
                    self.work_dir(task, repo_path) / "docs" / "sprints" / "current.md",
                    "resolved main + branch update\n",
                )
                self.commit_all(self.work_dir(task, repo_path), "docs: resolve sprint merge conflict")
                return AgentExecutionResult(
                    outcome="done",
                    detail="Resolved the merge conflict against main.",
                )

            def reviewer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task
                self.assertIsNone(carried_output)
                self.assertIn("Resolved the merge conflict against main.", prompt)
                return AgentExecutionResult(
                    outcome="approve",
                    detail="Approved after conflict resolution.",
                )

            executor.handlers.update(
                {
                    ("developer", 1): developer_one,
                    ("code_reviewer", 1): reviewer_one,
                    ("developer", 2): developer_two,
                    ("code_reviewer", 2): reviewer_two,
                }
            )

            orchestrator = ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows=self.workflows,
                agent_executor=executor,
            )

            # First pass: develop, test, review, then wait for a person.
            first = orchestrator.run_project(project.id)
            self.assertEqual(first.executed_task_ids, (task.id,))
            paused = store.get_task(task.id)
            assert paused is not None
            self.assertEqual(paused.status, "blocked")
            self.assertEqual(paused.workflow_current_step, "merge_approval")

            # `main` moves while the task waits for a person. The branch was
            # current when develop ran, so it is the merge, not a develop
            # refresh, that discovers the conflict.
            self.git(repo_path, "checkout", "main")
            self.write_text(
                repo_path / "docs" / "sprints" / "current.md",
                "main update\n",
            )
            self.commit_all(repo_path, "docs: main updates sprint state")

            orchestrator.resume_human_gate(task.id, outcome="approve")
            back_at_gate = store.get_task(task.id)
            assert back_at_gate is not None
            self.assertEqual(back_at_gate.status, "blocked")
            self.assertEqual(back_at_gate.workflow_current_step, "merge_approval")

            orchestrator.resume_human_gate(task.id, outcome="approve")
            updated_task = store.get_task(task.id)
            self.assertIsNotNone(updated_task)
            assert updated_task is not None
            self.assertEqual(updated_task.status, "done")
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            self.assertEqual(
                [r.workflow_step for r in step_runs],
                [
                    "develop", "test", "review", "merge",
                    "develop", "test", "review", "merge", "done",
                ],
            )
            self.assertEqual(
                [r.outcome for r in step_runs],
                [
                    "done", "success", "approve", "conflict",
                    "done", "success", "approve", "success", "success",
                ],
            )
            assert executor.capture("developer", 2).carried_output is not None
            self.assertIn(
                "Merge conflict against 'main'.",
                executor.capture("developer", 2).carried_output,
            )
            transitions = [
                event.payload
                for event in store.list_events(task_id=task.id)
                if event.event_type == "workflow.transition"
            ]
            self.assertIn(
                {
                    "from_step": "merge",
                    "to_step": "develop",
                    "trigger": "completion:conflict",
                },
                transitions,
            )

    def test_merge_conflict_resets_step_visit_budget_for_conflict_resolution_cycle(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "docs" / "sprints" / "current.md", "base\n")
        self.commit_all(repo_path, "docs: add sprint baseline")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["completion_guard_enabled"] = False
            project.settings["merge_approval"] = "human"
            project.settings["max_step_visits"] = 1
            store.save_project(project)
            branch = task.branch_name or "feat/task-1"
            self.git(repo_path, "checkout", "-b", branch)
            self.write_text(
                repo_path / "docs" / "sprints" / "current.md",
                "branch update\n",
            )
            self.write_text(repo_path / "ready.txt", "ready\n")
            self.commit_all(repo_path, "docs: branch updates sprint state")
            self.git(repo_path, "checkout", "main")
            executor = ScriptedAgentExecutor({})

            def developer_one(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                self.assertIsNone(carried_output)
                self.assertIn("Branch: feat/task-1", prompt)
                return AgentExecutionResult(
                    outcome="done",
                    detail="Task docs updated on the branch.",
                )

            def reviewer_one(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task
                self.assertIsNone(carried_output)
                self.assertIn("Task docs updated on the branch.", prompt)
                return AgentExecutionResult(
                    outcome="approve",
                    detail="Approved before merge.",
                )

            def developer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                assert carried_output is not None
                self.assertIn("Merge conflict against 'main'.", carried_output)
                self.assertIn("go back through code review", carried_output)
                self.assertNotIn("refs/foreman/base/", prompt)
                self.assertNotIn("Note from the worker's machine", prompt)
                merge_result = subprocess.run(
                    ["git", "merge", "main"],
                    cwd=self.work_dir(task, repo_path),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(merge_result.returncode, 0)
                self.write_text(
                    self.work_dir(task, repo_path) / "docs" / "sprints" / "current.md",
                    "resolved main + branch update\n",
                )
                self.commit_all(self.work_dir(task, repo_path), "docs: resolve sprint merge conflict")
                return AgentExecutionResult(
                    outcome="done",
                    detail="Resolved the merge conflict against main.",
                )

            def reviewer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task
                self.assertIsNone(carried_output)
                self.assertIn("Resolved the merge conflict against main.", prompt)
                return AgentExecutionResult(
                    outcome="approve",
                    detail="Approved after conflict resolution.",
                )

            executor.handlers.update(
                {
                    ("developer", 1): developer_one,
                    ("code_reviewer", 1): reviewer_one,
                    ("developer", 2): developer_two,
                    ("code_reviewer", 2): reviewer_two,
                }
            )

            orchestrator = ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows=self.workflows,
                agent_executor=executor,
            )

            # First pass: develop, test, review, then wait for a person.
            first = orchestrator.run_project(project.id)
            self.assertEqual(first.executed_task_ids, (task.id,))
            paused = store.get_task(task.id)
            assert paused is not None
            self.assertEqual(paused.status, "blocked")
            self.assertEqual(paused.workflow_current_step, "merge_approval")

            # `main` moves while the task waits for a person. The branch was
            # current when develop ran, so it is the merge, not a develop
            # refresh, that discovers the conflict.
            self.git(repo_path, "checkout", "main")
            self.write_text(
                repo_path / "docs" / "sprints" / "current.md",
                "main update\n",
            )
            self.commit_all(repo_path, "docs: main updates sprint state")

            orchestrator.resume_human_gate(task.id, outcome="approve")
            back_at_gate = store.get_task(task.id)
            assert back_at_gate is not None
            self.assertEqual(back_at_gate.status, "blocked")
            self.assertEqual(back_at_gate.workflow_current_step, "merge_approval")

            orchestrator.resume_human_gate(task.id, outcome="approve")
            updated_task = store.get_task(task.id)
            self.assertIsNotNone(updated_task)
            assert updated_task is not None
            self.assertEqual(updated_task.status, "done")
            self.assertEqual(
                updated_task.step_visit_counts,
                {
                    "develop": 1,
                    "test": 1,
                    "review": 1,
                    "merge_approval": 1,
                    "merge": 1,
                    "done": 1,
                },
            )
            reset_events = [
                event.payload
                for event in store.list_events(task_id=task.id)
                if event.event_type == "workflow.step_visit_reset"
            ]
            self.assertIn(
                {
                    "reason": "merge_conflict_recovery",
                    "from_step": "merge",
                    "to_step": "develop",
                },
                reset_events,
            )

    def test_prepare_task_branch_for_conflict_resolution_refreshes_existing_branch(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "docs" / "base.md", "baseline\n")
        self.commit_all(repo_path, "docs: add base docs")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(
                store,
                repo_path=repo_path,
                branch_name="feat/task-1",
            )
            project.settings["completion_guard_enabled"] = False
            store.save_project(project)

            self.git(repo_path, "checkout", "-b", task.branch_name)
            self.write_text(repo_path / "feature.txt", "task work\n")
            self.commit_all(repo_path, "feat: task work")

            self.git(repo_path, "checkout", "main")
            self.write_text(repo_path / "notes.txt", "main moved\n")
            self.commit_all(repo_path, "docs: main moves forward")

            carried_output, sync_event = prepare_task_branch_for_step(
                project=project,
                task=task,
                step="develop",
                reconciles=True,
                carried_output="Merge conflict against 'main'.",
            )

            self.assertIsNotNone(carried_output)
            assert carried_output is not None
            self.assertIn("refreshed branch 'feat/task-1'", carried_output)
            self.assertIsNotNone(sync_event)
            assert sync_event is not None
            self.assertEqual(sync_event[0], "engine.branch_sync")
            self.assertEqual(current_branch(repo_path), "feat/task-1")
            self.assertTrue((repo_path / "notes.txt").is_file())
            self.assertIn(
                "Merge branch 'main' into feat/task-1",
                self.git(repo_path, "log", "-1", "--pretty=%s").stdout.strip(),
            )

    def test_develop_visit_refreshes_a_stale_task_branch_from_main(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "docs" / "base.md", "baseline\n")
        self.commit_all(repo_path, "docs: add base docs")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(
                store,
                repo_path=repo_path,
                branch_name="feat/task-1",
            )

            self.git(repo_path, "checkout", "-b", task.branch_name)
            self.write_text(repo_path / "feature.txt", "task work\n")
            self.commit_all(repo_path, "feat: task work")
            self.git(repo_path, "checkout", "main")
            self.write_text(repo_path / "notes.txt", "main moved\n")
            self.commit_all(repo_path, "docs: main moves forward")
            self.git(repo_path, "checkout", task.branch_name)

            carried_output, sync_event = prepare_task_branch_for_step(
                project=project,
                task=task,
                step="develop",
                reconciles=True,
                carried_output=None,
            )

            self.assertIsNotNone(sync_event)
            assert sync_event is not None
            self.assertEqual(sync_event[0], "engine.branch_sync")
            self.assertEqual(sync_event[1]["mode"], "refresh")
            self.assertEqual(sync_event[1]["commits_behind"], 1)
            self.assertIn("refreshed branch 'feat/task-1'", carried_output or "")
            self.assertTrue((repo_path / "notes.txt").is_file())
            self.assertEqual(current_branch(repo_path), "feat/task-1")

            # Up to date now: a second visit does nothing and carries nothing.
            again, again_event = prepare_task_branch_for_step(
                project=project,
                task=task,
                step="develop",
                reconciles=True,
                carried_output=None,
            )
            self.assertIsNone(again)
            self.assertIsNone(again_event)

    def test_develop_visit_records_a_skipped_refresh_when_the_tree_is_dirty(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "docs" / "base.md", "baseline\n")
        self.commit_all(repo_path, "docs: add base docs")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(
                store,
                repo_path=repo_path,
                branch_name="feat/task-1",
            )
            self.git(repo_path, "checkout", "-b", task.branch_name)
            self.write_text(repo_path / "feature.txt", "task work\n")
            self.commit_all(repo_path, "feat: task work")
            self.git(repo_path, "checkout", "main")
            self.write_text(repo_path / "notes.txt", "main moved\n")
            self.commit_all(repo_path, "docs: main moves forward")
            self.git(repo_path, "checkout", task.branch_name)
            self.write_text(repo_path / "feature.txt", "cut-off edit\n")

            carried_output, sync_event = prepare_task_branch_for_step(
                project=project,
                task=task,
                step="develop",
                reconciles=True,
                carried_output=None,
            )

            assert sync_event is not None
            self.assertEqual(sync_event[0], "engine.branch_sync")
            self.assertEqual(sync_event[1]["mode"], "refresh_skipped_dirty")
            self.assertEqual(sync_event[1]["commits_behind"], 1)
            self.assertIn("uncommitted", carried_output or "")
            self.assertIn("commit it", carried_output or "")
            self.assertNotIn("discard", carried_output or "")
            self.assertFalse((repo_path / "notes.txt").exists())

            # Cut off again before the work is saved: the event is recorded
            # again, the note is not repeated.
            again, again_event = prepare_task_branch_for_step(
                project=project,
                task=task,
                step="develop",
                reconciles=True,
                carried_output=carried_output,
            )
            assert again_event is not None
            self.assertEqual(again_event[1]["mode"], "refresh_skipped_dirty")
            self.assertEqual(again, carried_output)

    def test_develop_visit_resumes_on_a_branch_with_an_unconcluded_merge(self) -> None:
        from foreman.repo.git import checkout_branch, merge_in_progress

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "shared.txt", "original\n")
        self.commit_all(repo_path, "chore: shared file")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(
                store,
                repo_path=repo_path,
                branch_name="feat/task-1",
            )

            self.git(repo_path, "checkout", "-b", task.branch_name)
            self.write_text(repo_path / "shared.txt", "task version\n")
            self.commit_all(repo_path, "feat: task edit")
            self.git(repo_path, "checkout", "main")
            self.write_text(repo_path / "shared.txt", "main version\n")
            self.commit_all(repo_path, "fix: main edit")
            self.git(repo_path, "checkout", task.branch_name)
            # The previous pass started the merge and was cut off mid-resolution.
            merge = subprocess.run(
                ["git", "merge", "main"], cwd=repo_path, capture_output=True, text=True, check=False
            )
            self.assertNotEqual(merge.returncode, 0)
            self.assertTrue(merge_in_progress(repo_path))

            # The checkout the engine performs before every step must not
            # trip over the unresolved index.
            checkout_branch(repo_path, task.branch_name, create=True, base_branch="main")

            carried_output, sync_event = prepare_task_branch_for_step(
                project=project,
                task=task,
                step="develop",
                reconciles=True,
                carried_output="Merge conflict against 'main'.",
            )

            self.assertIsNotNone(sync_event)
            assert sync_event is not None
            self.assertEqual(sync_event[0], "engine.branch_sync")
            self.assertEqual(sync_event[1]["mode"], "merge_in_progress")
            self.assertIn("MERGE_HEAD", carried_output or "")
            self.assertTrue(
                merge_in_progress(repo_path),
                "the developer's half-resolved merge must survive the visit",
            )
            self.assertEqual(current_branch(repo_path), "feat/task-1")

    def test_develop_visit_hands_a_conflicting_refresh_to_the_developer(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "shared.txt", "original\n")
        self.commit_all(repo_path, "chore: shared file")

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(
                store,
                repo_path=repo_path,
                branch_name="feat/task-1",
            )

            self.git(repo_path, "checkout", "-b", task.branch_name)
            self.write_text(repo_path / "shared.txt", "task version\n")
            self.commit_all(repo_path, "feat: task edit")
            self.git(repo_path, "checkout", "main")
            self.write_text(repo_path / "shared.txt", "main version\n")
            self.commit_all(repo_path, "fix: main edit")
            self.git(repo_path, "checkout", task.branch_name)

            carried_output, sync_event = prepare_task_branch_for_step(
                project=project,
                task=task,
                step="develop",
                reconciles=True,
                carried_output=None,
            )

            self.assertIsNotNone(sync_event)
            assert sync_event is not None
            self.assertEqual(sync_event[0], "engine.branch_sync_conflict")
            self.assertEqual(sync_event[1]["mode"], "refresh_conflict")
            self.assertEqual(
                sync_event[1]["target_sha"],
                self.git(repo_path, "rev-parse", "refs/heads/main").stdout.strip(),
            )
            self.assertIn("conflicts", carried_output or "")
            self.assertNotIn("refs/foreman/base/", carried_output or "")
            self.assertEqual(current_branch(repo_path), "feat/task-1")
            self.assertEqual(
                self.git(repo_path, "for-each-ref", "refs/foreman/").stdout.strip(),
                "",
                "steps on the server do not create worker base refs",
            )
            self.assertEqual(
                self.git(repo_path, "status", "--porcelain").stdout.strip(),
                "",
                "a failed refresh must be aborted, leaving the tree clean for the developer",
            )

    def test_a_commit_on_the_default_branch_during_a_step_does_not_block_the_task(self) -> None:
        """The operator's branch is theirs: it may move while a task runs."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                # Somebody else lands a commit on main while the agent works.
                self.git(repo_path, "checkout", "-q", "--detach", "main")
                self.write_text(repo_path / "operator.txt", "unrelated\n")
                self.git(repo_path, "add", "operator.txt")
                self.git(repo_path, "commit", "-q", "-m", "chore: operator commit")
                self.git(repo_path, "update-ref", "refs/heads/main", "HEAD")
                tree = self.work_dir(task, repo_path)
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "feat: implement")
                return AgentExecutionResult(outcome="error", detail="stop after one step")

            self._run_with_developer(store, project, developer)

            self.assertEqual(
                [
                    e
                    for e in store.list_events(task_id=task.id)
                    if e.event_type == "engine.branch_violation"
                ],
                [],
            )
            self.assertNotIn("default branch", store.get_task(task.id).blocked_reason or "")

    def test_task_commits_reaching_the_default_branch_before_the_merge_step_block_the_task(
        self,
    ) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                tree = self.work_dir(task, repo_path)
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "feat: unreviewed work")
                # The agent moves main to its own commit, skipping review.
                self.git(tree, "update-ref", "refs/heads/main", "HEAD")
                return AgentExecutionResult(outcome="done", detail="Implemented.")

            orchestrator, executor, _ = self._run_with_developer(store, project, developer)

            stored = store.get_task(task.id)
            self.assertEqual(stored.status, "blocked")
            self.assertIn("before the merge step", stored.blocked_reason)
            self.assertEqual(executor.call_counts.get("code_reviewer", 0), 0)
            violations = [
                e for e in store.list_events(task_id=task.id) if e.event_type == "engine.branch_violation"
            ]
            self.assertEqual(len(violations), 1)
            self.assertEqual(len(violations[0].payload["commits"]), 1)

    def _operator_commit_on_main(self, repo_path: Path, name: str) -> str:
        """Somebody else lands a commit on main while the agent works."""

        self.git(repo_path, "checkout", "-q", "--detach", "main")
        self.write_text(repo_path / name, "unrelated\n")
        self.git(repo_path, "add", name)
        self.git(repo_path, "commit", "-q", "-m", f"chore: operator commit {name}")
        sha = self.git(repo_path, "rev-parse", "HEAD").stdout.strip()
        self.git(repo_path, "update-ref", "refs/heads/main", sha)
        return sha

    def _branch_violations(self, store: ForemanStore, task_id: str) -> list:
        return [
            e for e in store.list_events(task_id=task_id) if e.event_type == "engine.branch_violation"
        ]

    def test_merging_the_default_branchs_new_commit_into_the_task_branch_is_not_a_leak(
        self,
    ) -> None:
        """FOR-118: main moves during the step and the agent merges it in."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            landed: list[str] = []

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                tree = self.work_dir(task, repo_path)
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "feat: implement")
                landed.append(self._operator_commit_on_main(repo_path, "operator.txt"))
                self.git(tree, "merge", "-q", "--no-edit", "main")
                return AgentExecutionResult(outcome="done", detail="Implemented.")

            orchestrator, executor, _ = self._run_with_developer(store, project, developer)

            branch = store.get_task(task.id).branch_name
            # The merge really brought main's new commit into the task branch.
            self.git(repo_path, "merge-base", "--is-ancestor", landed[0], branch)
            self.assertEqual(self._branch_violations(store, task.id), [])
            self.assertNotIn("before the merge step", store.get_task(task.id).blocked_reason or "")

    def test_fast_forwarding_the_task_branch_to_the_default_branch_is_not_a_leak(self) -> None:
        """FOR-118: with nothing of its own yet, the agent's merge of main fast-forwards."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            landed: list[str] = []

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                tree = self.work_dir(task, repo_path)
                landed.append(self._operator_commit_on_main(repo_path, "operator.txt"))
                self.git(tree, "merge", "-q", "--ff-only", "main")
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "feat: implement")
                return AgentExecutionResult(outcome="done", detail="Implemented.")

            self._run_with_developer(store, project, developer)

            branch = store.get_task(task.id).branch_name
            self.git(repo_path, "merge-base", "--is-ancestor", landed[0], branch)
            self.assertEqual(self._branch_violations(store, task.id), [])
            self.assertNotIn("before the merge step", store.get_task(task.id).blocked_reason or "")

    def test_the_tasks_commit_pushed_to_a_default_branch_that_also_moved_is_blocked(
        self,
    ) -> None:
        """FOR-118: merging main in does not hide the task's own commit reaching it."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            own: list[str] = []
            landed: list[str] = []

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                tree = self.work_dir(task, repo_path)
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "feat: unreviewed work")
                own.append(self.git(tree, "rev-parse", "HEAD").stdout.strip())
                landed.append(self._operator_commit_on_main(repo_path, "operator.txt"))
                self.git(tree, "merge", "-q", "--no-edit", "main")
                # The agent then pushes its branch to main, skipping review.
                self.git(tree, "update-ref", "refs/heads/main", "HEAD")
                return AgentExecutionResult(outcome="done", detail="Implemented.")

            orchestrator, executor, _ = self._run_with_developer(store, project, developer)

            stored = store.get_task(task.id)
            self.assertEqual(stored.status, "blocked")
            self.assertIn("before the merge step", stored.blocked_reason)
            self.assertEqual(executor.call_counts.get("code_reviewer", 0), 0)
            violations = self._branch_violations(store, task.id)
            self.assertEqual(len(violations), 1)
            commits = violations[0].payload["commits"]
            self.assertIn(own[0], commits)
            # The operator's commit is main's own, not blamed on the task.
            self.assertNotIn(landed[0], commits)

    def test_a_leak_whose_commit_message_says_fast_forward_blocks_the_task(self) -> None:
        """FOR-133 (n1): a commit message is never read as the operation that made it."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            own: list[str] = []

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                tree = self.work_dir(task, repo_path)
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "fix: fast-forward the queue")
                own.append(self.git(tree, "rev-parse", "HEAD").stdout.strip())
                self.git(tree, "update-ref", "refs/heads/main", "HEAD")
                return AgentExecutionResult(outcome="done", detail="Implemented.")

            orchestrator, executor, _ = self._run_with_developer(store, project, developer)

            stored = store.get_task(task.id)
            self.assertEqual(stored.status, "blocked")
            self.assertIn("before the merge step", stored.blocked_reason)
            self.assertEqual(executor.call_counts.get("code_reviewer", 0), 0)
            violations = self._branch_violations(store, task.id)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].payload["commits"], own)

    def test_a_commit_made_detached_in_the_tasks_worktree_put_on_main_and_merged_in_blocks(
        self,
    ) -> None:
        """FOR-135 (n5): main had it first, but the task's own worktree made it."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            own: list[str] = []

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                tree = self.work_dir(task, repo_path)
                self.assertNotEqual(tree.resolve(), repo_path.resolve())
                branch = self.git(tree, "branch", "--show-current").stdout.strip()
                self.git(tree, "checkout", "-q", "--detach")
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "feat: unreviewed work")
                own.append(self.git(tree, "rev-parse", "HEAD").stdout.strip())
                self.git(tree, "update-ref", "refs/heads/main", "HEAD")
                # A second later, so main had it first by the clock.
                time.sleep(1.1)
                self.git(tree, "checkout", "-q", branch)
                self.git(tree, "merge", "-q", "--no-edit", "main")
                return AgentExecutionResult(outcome="done", detail="Implemented.")

            orchestrator, executor, _ = self._run_with_developer(store, project, developer)

            stored = store.get_task(task.id)
            self.assertEqual(stored.status, "blocked")
            self.assertIn("before the merge step", stored.blocked_reason)
            self.assertEqual(executor.call_counts.get("code_reviewer", 0), 0)
            violations = self._branch_violations(store, task.id)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].payload["commits"], own)

    def test_merging_a_default_branch_that_moved_is_not_blocked_whatever_its_messages_say(
        self,
    ) -> None:
        """FOR-133: main moves during the step, in the same second, and the agent merges it."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            landed: list[str] = []

            def developer(*, task: Task, prompt: str, carried_output: str | None):
                tree = self.work_dir(task, repo_path)
                (tree / "ready.txt").write_text("ok\n")
                self.commit_all(tree, "fix: reset: rebase the fast-forward queue")
                landed.append(self._operator_commit_on_main(repo_path, "operator.txt"))
                self.git(tree, "merge", "-q", "--no-edit", "main")
                landed.append(self._operator_commit_on_main(repo_path, "operator2.txt"))
                self.git(tree, "merge", "-q", "--no-edit", "main")
                return AgentExecutionResult(outcome="done", detail="Implemented.")

            self._run_with_developer(store, project, developer)

            branch = store.get_task(task.id).branch_name
            for sha in landed:
                self.git(repo_path, "merge-base", "--is-ancestor", sha, branch)
            self.assertEqual(self._branch_violations(store, task.id), [])
            self.assertNotIn("before the merge step", store.get_task(task.id).blocked_reason or "")

    def test_commits_a_refresh_brought_in_from_the_default_branch_are_not_the_tasks_own(self) -> None:
        from foreman.repo.git import head_sha, task_commits_on_default_branch

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        start = head_sha(str(repo_path), "refs/heads/main")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        self.write_text(repo_path / "own.txt", "own\n")
        self.commit_all(repo_path, "feat: own work")
        # main moves, then the task branch is refreshed from it
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "other.txt", "other\n")
        self.commit_all(repo_path, "chore: someone else")
        refreshed = head_sha(str(repo_path), "refs/heads/main")
        self.git(repo_path, "checkout", "-q", "feat/x")
        self.git(repo_path, "merge", "-q", "--no-edit", "main")
        # main moves again
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "third.txt", "third\n")
        self.commit_all(repo_path, "chore: and again")

        def leaked() -> tuple[str, ...]:
            return task_commits_on_default_branch(
                str(repo_path),
                task_branch="feat/x",
                default_branch="main",
                default_shas_seen=(start, refreshed),
            )

        self.assertEqual(leaked(), ())
        self.git(repo_path, "merge", "-q", "--no-edit", "feat/x")
        self.assertEqual(len(leaked()), 2)  # the task's commit and its refresh merge


if __name__ == "__main__":
    unittest.main()


class BranchBehindAtMergeTests(OrchestratorTestCase):
    """ADR-0026: a branch behind the default branch is updated and tested again."""

    def test_branch_behind_at_merge_is_updated_tested_reviewed_and_merged(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["completion_guard_enabled"] = False
            project.settings["merge_approval"] = "human"
            store.save_project(project)
            branch = task.branch_name or "feat/task-1"
            self.git(repo_path, "checkout", "-b", branch)
            self.write_text(repo_path / "ready.txt", "ready\n")
            self.commit_all(repo_path, "feat: branch work")
            self.git(repo_path, "checkout", "main")
            executor = ScriptedAgentExecutor({})

            def developer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                return AgentExecutionResult(outcome="done", detail="Work done on the branch.")

            def reviewer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                return AgentExecutionResult(outcome="approve", detail="Approved.")

            executor.handlers.update(
                {
                    ("developer", 1): developer,
                    ("code_reviewer", 1): reviewer,
                    ("code_reviewer", 2): reviewer,
                }
            )
            orchestrator = ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows=self.workflows,
                agent_executor=executor,
            )

            orchestrator.run_project(project.id)
            paused = store.get_task(task.id)
            assert paused is not None
            self.assertEqual(paused.workflow_current_step, "merge_approval")
            reviewed_head = self.git(repo_path, "rev-parse", branch).stdout.strip()

            # `main` moves while the task waits for the person.
            self.write_text(repo_path / "other.txt", "other\n")
            self.commit_all(repo_path, "feat: other work lands on main")
            main_head = self.git(repo_path, "rev-parse", "main").stdout.strip()
            operator_branch = current_branch(repo_path)

            # Approved, but the branch is behind: updated, back at the test
            # step, and the new head goes through review and approval again.
            orchestrator.resume_human_gate(task.id, outcome="approve")
            again = store.get_task(task.id)
            assert again is not None
            self.assertEqual(again.status, "blocked")
            self.assertEqual(again.workflow_current_step, "merge_approval")
            self.assertEqual(self.git(repo_path, "rev-parse", "main").stdout.strip(), main_head)
            new_head = self.git(repo_path, "rev-parse", branch).stdout.strip()
            self.assertNotEqual(new_head, reviewed_head)
            self.git(repo_path, "merge-base", "--is-ancestor", main_head, branch)
            self.assertEqual(current_branch(repo_path), operator_branch)

            orchestrator.resume_human_gate(task.id, outcome="approve")
            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done")
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in step_runs],
                [
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "updated"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            self.assertEqual(
                self.git(repo_path, "show", "main:other.txt").stdout, "other\n"
            )
            self.assertEqual(
                self.git(repo_path, "show", "main:ready.txt").stdout, "ready\n"
            )


class BranchBehindAtTestTests(OrchestratorTestCase):
    """FOR-315: a branch behind main is brought up to date when entering the test step."""

    def test_branch_behind_at_test_is_updated_tested_on_merged_commit_and_merges_without_update_round(
        self,
    ) -> None:
        from foreman.repo.git import head_sha

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        tested_shas_path = repo_path.parent / "tested_shas.txt"

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["completion_guard_enabled"] = False
            project.settings["merge_approval"] = "auto"
            project.settings["test_command"] = (
                f'test -f other.txt && test -f feature.txt && git rev-parse HEAD >> "{tested_shas_path}"'
            )
            store.save_project(project)
            dev_head: list[str] = []
            main_after_dev: list[str] = []
            executor = ScriptedAgentExecutor({})

            def developer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                work_dir = self.work_dir(task, repo_path)
                self.write_text(work_dir / "feature.txt", "implemented\n")
                self.commit_all(work_dir, "feat: add feature")
                dev_head.append(head_sha(work_dir) or "")
                # Default branch advances cleanly while the developer is working.
                self.write_text(repo_path / "other.txt", "from another task\n")
                self.commit_all(repo_path, "feat: another task lands on main")
                main_after_dev.append(head_sha(repo_path, "refs/heads/main") or "")
                return AgentExecutionResult(outcome="done", detail="Feature implemented.")

            def reviewer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task, prompt, carried_output
                return AgentExecutionResult(outcome="approve", detail="Looks good.")

            executor.handlers.update({("developer", 1): developer, ("code_reviewer", 1): reviewer})
            orchestrator = ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows=self.workflows,
                agent_executor=executor,
            )

            orchestrator.run_project(project.id)

            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done", done.blocked_reason)
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            # Updated at test, so merge lands straight away without a merge_update round.
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in step_runs],
                [
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            tested_shas = tested_shas_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(tested_shas), 1)
            merged_commit = tested_shas[0]
            self.assertNotEqual(merged_commit, dev_head[0])
            self.git(repo_path, "merge-base", "--is-ancestor", main_after_dev[0], merged_commit)

            sync_events = [
                e.payload
                for e in store.list_events(task_id=task.id)
                if e.event_type == "engine.branch_sync"
            ]
            self.assertEqual(len(sync_events), 1)
            self.assertEqual(sync_events[0]["step"], "test")
            self.assertEqual(sync_events[0]["mode"], "test_update")
            self.assertEqual(sync_events[0]["commits_behind"], 1)
            self.assertEqual(sync_events[0]["target_sha"], main_after_dev[0])

            [test_fact] = [f for f in store.facts(task.id) if f.name == "tests.result"]
            self.assertEqual(test_fact.subject.commit, merged_commit)
            self.assertEqual(test_fact.value["exit_code"], 0)
            [test_run_event] = [
                e.payload
                for e in store.list_events(task_id=task.id)
                if e.event_type == "engine.test_run"
            ]
            self.assertEqual(test_run_event["head_sha"], merged_commit)
            self.assertEqual(self.git(repo_path, "show", "main:feature.txt").stdout, "implemented\n")
            self.assertEqual(self.git(repo_path, "show", "main:other.txt").stdout, "from another task\n")

    def test_conflict_at_test_sends_back_to_develop_with_guidance_and_runs_no_test(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "shared.txt", "base\n")
        self.commit_all(repo_path, "chore: baseline shared file")
        tested_shas_path = repo_path.parent / "tested_shas.txt"

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["completion_guard_enabled"] = False
            project.settings["merge_approval"] = "auto"
            project.settings["test_command"] = f'git rev-parse HEAD >> "{tested_shas_path}"'
            store.save_project(project)
            executor = ScriptedAgentExecutor({})

            def developer_one(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                work_dir = self.work_dir(task, repo_path)
                self.write_text(work_dir / "shared.txt", "task version\n")
                self.commit_all(work_dir, "feat: task edits shared file")
                # Default branch moves with a conflicting edit before the test step runs.
                self.write_text(repo_path / "shared.txt", "main version\n")
                self.commit_all(repo_path, "feat: main edits shared file")
                return AgentExecutionResult(outcome="done", detail="First develop pass done.")

            def developer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                assert carried_output is not None
                self.assertIn("Merge conflict against 'main'.", carried_output)
                self.assertFalse(
                    tested_shas_path.exists(),
                    "test command must not have run when the test-step sync conflicted",
                )
                work_dir = self.work_dir(task, repo_path)
                merge = subprocess.run(
                    ["git", "merge", "main"],
                    cwd=work_dir,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(merge.returncode, 0)
                self.write_text(work_dir / "shared.txt", "resolved task + main\n")
                self.commit_all(work_dir, "fix: resolve conflict with main")
                return AgentExecutionResult(outcome="done", detail="Conflict resolved.")

            def reviewer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task, prompt, carried_output
                return AgentExecutionResult(outcome="approve", detail="Approved.")

            executor.handlers.update(
                {
                    ("developer", 1): developer_one,
                    ("developer", 2): developer_two,
                    ("code_reviewer", 1): reviewer,
                }
            )
            orchestrator = ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows=self.workflows,
                agent_executor=executor,
            )

            orchestrator.run_project(project.id)

            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done", done.blocked_reason)
            step_runs = [
                r
                for r in store.list_runs(task_id=task.id)
                if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
            ]
            self.assertEqual(
                [(r.workflow_step, r.outcome) for r in step_runs],
                [
                    ("develop", "done"),
                    ("test", "conflict"),
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            # Tests ran only once — after the conflict was resolved.
            self.assertEqual(len(tested_shas_path.read_text(encoding="utf-8").splitlines()), 1)
            test_runs = [
                e for e in store.list_events(task_id=task.id) if e.event_type == "engine.test_run"
            ]
            self.assertEqual(len(test_runs), 1)
            transitions = [
                e.payload
                for e in store.list_events(task_id=task.id)
                if e.event_type == "workflow.transition"
            ]
            self.assertIn(
                {"from_step": "test", "to_step": "develop", "trigger": "completion:conflict"},
                transitions,
            )
            self.assertEqual(
                self.git(repo_path, "show", "main:shared.txt").stdout,
                "resolved task + main\n",
            )

    def test_conflict_at_test_without_a_route_runs_the_tests_and_the_merge_step_handles_it(self) -> None:
        """FOR-F235: a project's own workflow may route a conflict from its merge step alone."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "shared.txt", "base\n")
        self.commit_all(repo_path, "chore: baseline shared file")
        shipped = self.workflows["development"]
        own = replace(
            shipped,
            transitions=tuple(
                t
                for t in shipped.transitions
                if (t.from_step, t.trigger) != ("test", "completion:conflict")
            ),
        )
        self.assertEqual(len(own.transitions), len(shipped.transitions) - 1)

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["completion_guard_enabled"] = False
            project.settings["merge_approval"] = "auto"
            project.settings["test_command"] = "test -f shared.txt"
            store.save_project(project)

            def developer_one(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                work_dir = self.work_dir(task, repo_path)
                self.write_text(work_dir / "shared.txt", "task version\n")
                self.commit_all(work_dir, "feat: task edits shared file")
                self.write_text(repo_path / "shared.txt", "main version\n")
                self.commit_all(repo_path, "feat: main edits shared file")
                return AgentExecutionResult(outcome="done", detail="First develop pass done.")

            def developer_two(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                self.assertIn("Merge conflict against 'main'.", carried_output or "")
                work_dir = self.work_dir(task, repo_path)
                subprocess.run(["git", "merge", "main"], cwd=work_dir, capture_output=True, check=False)
                self.write_text(work_dir / "shared.txt", "resolved task + main\n")
                self.commit_all(work_dir, "fix: resolve conflict with main")
                return AgentExecutionResult(outcome="done", detail="Conflict resolved.")

            def reviewer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task, prompt, carried_output
                return AgentExecutionResult(outcome="approve", detail="Approved.")

            executor = ScriptedAgentExecutor(
                {
                    ("developer", 1): developer_one,
                    ("developer", 2): developer_two,
                    ("code_reviewer", 1): reviewer,
                    ("code_reviewer", 2): reviewer,
                }
            )
            ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows={**self.workflows, "development": own},
                agent_executor=executor,
            ).run_project(project.id)

            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done", done.blocked_reason)
            self.assertEqual(
                [
                    (r.workflow_step, r.outcome)
                    for r in store.list_runs(task_id=task.id)
                    if r.role_id not in {"_builtin:orchestrator", "_builtin:human_gate"}
                ],
                [
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "conflict"),
                    ("develop", "done"),
                    ("test", "success"),
                    ("review", "approve"),
                    ("merge", "success"),
                    ("done", "success"),
                ],
            )
            events = store.list_events(task_id=task.id)
            self.assertNotIn("workflow.no_transition", [e.event_type for e in events])
            # The second is develop's own, as it takes up the merge step's conflict.
            self.assertEqual(
                [
                    (e.payload["step"], e.payload["mode"])
                    for e in events
                    if e.event_type == "engine.branch_sync_conflict"
                ],
                [("test", "test_update_conflict"), ("develop", "merge_conflict_recovery")],
            )

    def test_up_to_date_branch_enters_test_step_unchanged_and_merges(self) -> None:
        from foreman.repo.git import head_sha

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        tested_shas_path = repo_path.parent / "tested_shas.txt"

        with ForemanStore(db_path) as store:
            store.initialize()
            project, _, task = self.seed_project(store, repo_path=repo_path)
            project.settings["completion_guard_enabled"] = False
            project.settings["merge_approval"] = "auto"
            project.settings["test_command"] = f'git rev-parse HEAD >> "{tested_shas_path}"'
            store.save_project(project)
            dev_head: list[str] = []
            executor = ScriptedAgentExecutor({})

            def developer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                work_dir = self.work_dir(task, repo_path)
                self.write_text(work_dir / "feature.txt", "clean\n")
                self.commit_all(work_dir, "feat: clean feature")
                dev_head.append(head_sha(work_dir) or "")
                return AgentExecutionResult(outcome="done", detail="Done.")

            def reviewer(*, task: Task, prompt: str, carried_output: str | None) -> AgentExecutionResult:
                del task, prompt, carried_output
                return AgentExecutionResult(outcome="approve", detail="Approved.")

            executor.handlers.update({("developer", 1): developer, ("code_reviewer", 1): reviewer})
            orchestrator = ForemanOrchestrator(
                store,
                roles=self.roles,
                workflows=self.workflows,
                agent_executor=executor,
            )

            orchestrator.run_project(project.id)

            done = store.get_task(task.id)
            assert done is not None
            self.assertEqual(done.status, "done", done.blocked_reason)
            self.assertEqual(tested_shas_path.read_text(encoding="utf-8").splitlines(), dev_head)
            self.assertEqual(
                [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.branch_sync"],
                [],
            )
