"""Merge waivers hold after unblock while the branch's diff against main is
unchanged, and require a new waiver when the branch's own content changes (FOR-99).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from foreman.domain.models import CompletionEvidence, Project, Sprint, Task
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.builtins.completion import CompletionGuard
from foreman.mutations import Mutations
from foreman.repo.git import head_sha
from foreman.repo.worktrees import WorktreeManager
from foreman.store import ForemanStore

from engine_support import RepoTestCase


class MergeWaiverAfterUnblockTests(RepoTestCase):
    def _init_repo_with_docs_branch(
        self,
        *,
        initial_readme: str = "# Repo\nline 2\nline 3\nline 4\nline 5\n",
        branch_readme: str | None = "# Repo\nbranch edit\nline 3\nline 4\nline 5\n",
        branch_name: str = "feat/waived-task",
    ) -> tuple[Path, ForemanStore, Project, Task, Path]:
        repo_path, db_path = self.create_workspace()
        self.git(repo_path, "init")
        self.git(repo_path, "checkout", "-b", "main")
        self.git(repo_path, "config", "user.email", "foreman-tests@example.com")
        self.git(repo_path, "config", "user.name", "Foreman Tests")
        self.write_text(repo_path / ".gitignore", ".foreman/\n")
        self.write_text(repo_path / "README.md", initial_readme)
        self.write_text(repo_path / "app.py", "def ok():\n    return True\n")
        self.commit_all(repo_path, "chore: initial")

        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project = Project(
            id="proj-waiver",
            name="Waiver Repo",
            repo_path=str(repo_path),
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-waiver",
            project_id=project.id,
            title="Waiver Sprint",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)

        task = Task(
            id="task-waiver",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Waived task",
            task_type="feature",
            status="in_progress",
            acceptance_criteria="Criteria met",
            workflow_current_step="merge",
            branch_name=branch_name,
        )
        worktree = WorktreeManager(project).ensure(task)
        if branch_readme is not None:
            self.write_text(worktree / "README.md", branch_readme)
            self.commit_all(worktree, "docs: update readme")
        else:
            self.git(worktree, "commit", "--allow-empty", "-m", "chore: empty branch commit")

        task.worktree_path = str(worktree)
        store.save_task(task)
        return repo_path, store, project, store.get_task(task.id), worktree

    @staticmethod
    def _passing_evidence(
        task: Task,
        head: str,
        changed_files: tuple[str, ...],
    ) -> CompletionEvidence:
        return CompletionEvidence(
            task_id=task.id,
            task_title=task.title,
            acceptance_criteria=task.acceptance_criteria or "Criteria met",
            changed_files=changed_files,
            head_sha=head,
            tests_status="passed",
            proof_status="passed",
            review_outcome="approve",
            reviewed_sha=head,
        )

    def test_waive_and_unblock_merges_without_second_waiver_when_main_moves(self) -> None:
        repo_path, store, project, task, worktree = self._init_repo_with_docs_branch()
        mutations = Mutations(store, via="cli", actor="mario")

        first_head = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert first_head is not None

        # 1. First merge blocks on docs_only_impl_task.
        blocked = BuiltinExecutor().execute(
            "_builtin:merge",
            project=project,
            task=task,
            step_id="merge",
            carried_output=None,
            store=store,
            evidence_builder=lambda t, _p: self._passing_evidence(t, first_head, ("README.md",)),
        )
        self.assertEqual(blocked.outcome, "blocked")
        task.status = "blocked"
        task.blocked_reason = blocked.detail
        store.save_task(task)

        # 2. Human waives docs_only_impl_task and unblocks the task.
        mutations.waive_merge(
            task, waiver_type="docs_only_impl_task", reason="Docs-only fix requested"
        )
        task = mutations.unblock_task(store.get_task(task.id))
        self.assertEqual(task.status, "todo")

        # 3. Meanwhile main moves (both another file and a non-overlapping edit to README.md),
        #    as when another task lands in the integration worktree, and the resumed branch
        #    merges updated main (new head_sha, same diff against main).
        integration = WorktreeManager(project).ensure_integration()
        self.write_text(integration / "other.py", "value = 42\n")
        self.write_text(
            integration / "README.md",
            "# Repo\nline 2\nline 3\nline 4\nline 5\nupstream note on main\n",
        )
        self.commit_all(integration, "feat: move main while task re-runs")
        self.git(worktree, "merge", "--no-edit", "main")
        moved_head = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert moved_head is not None and moved_head != first_head

        # 4. Merge runs again with the new head_sha and succeeds without a second waiver.
        merged = BuiltinExecutor().execute(
            "_builtin:merge",
            project=project,
            task=task,
            step_id="merge",
            carried_output=None,
            store=store,
            evidence_builder=lambda t, _p: self._passing_evidence(t, moved_head, ("README.md",)),
        )
        self.assertEqual(merged.outcome, "success", merged.detail)
        main_readme = self.git(repo_path, "show", "main:README.md").stdout
        self.assertIn("branch edit", main_readme)
        self.assertIn("upstream note on main", main_readme)

    def test_branch_content_change_after_waiver_still_needs_new_waiver(self) -> None:
        repo_path, store, project, task, worktree = self._init_repo_with_docs_branch()
        mutations = Mutations(store, via="cli", actor="mario")

        first_head = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert first_head is not None
        task.status = "blocked"
        store.save_task(task)
        mutations.waive_merge(
            task, waiver_type="docs_only_impl_task", reason="Docs-only fix requested"
        )
        task = mutations.unblock_task(store.get_task(task.id))

        # Main moves and is merged in, then the branch makes an additional edit.
        self.write_text(repo_path / "other.py", "value = 1\n")
        self.commit_all(repo_path, "chore: main advances")
        self.git(worktree, "merge", "--no-edit", "main")
        self.write_text(
            worktree / "README.md",
            "# Repo\nbranch edit PLUS follow-up edit\nline 3\nline 4\nline 5\n",
        )
        self.commit_all(worktree, "docs: second branch change after waiver")
        edited_head = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert edited_head is not None

        refused = BuiltinExecutor().execute(
            "_builtin:merge",
            project=project,
            task=task,
            step_id="merge",
            carried_output=None,
            store=store,
            evidence_builder=lambda t, _p: self._passing_evidence(t, edited_head, ("README.md",)),
        )
        self.assertEqual(refused.outcome, "blocked")
        self.assertIn("only docs or tests changed", refused.detail)

    def test_no_code_delta_waiver_survives_main_move_and_invalidates_on_edit_or_revoke(
        self,
    ) -> None:
        repo_path, store, project, task, worktree = self._init_repo_with_docs_branch(
            branch_readme=None, branch_name="feat/empty-delta"
        )
        mutations = Mutations(store, via="cli", actor="mario")
        guard = CompletionGuard()

        waiver = mutations.waive_merge(
            task, waiver_type="no_code_delta", reason="No-op after upstream landed"
        )
        self.write_text(repo_path / "upstream.py", "x = 1\n")
        self.commit_all(repo_path, "feat: main advances")
        self.git(worktree, "merge", "--no-edit", "main")
        merged_head = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert merged_head is not None

        evidence = self._passing_evidence(task, merged_head, ())
        self.assertIsNone(guard._completion_guard_block_reason(task, evidence, project, store))

        # Revoking the waiver blocks again.
        store.revoke_merge_waiver(waiver.id)
        refused = guard._completion_guard_block_reason(task, evidence, project, store)
        self.assertIn("no file changes", refused or "")

        # Re-waiving at merged_head clears it, then changing branch content requires a new waiver.
        mutations.waive_merge(task, waiver_type="no_code_delta", reason="Re-waived")
        self.assertIsNone(guard._completion_guard_block_reason(task, evidence, project, store))

        self.write_text(worktree / "docs" / "extra.md", "new note\n")
        self.commit_all(worktree, "docs: add note")
        new_head = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert new_head is not None
        changed_evidence = replace(evidence, head_sha=new_head, changed_files=("docs/extra.md",))
        refused_after_edit = guard._completion_guard_block_reason(
            task, changed_evidence, project, store
        )
        self.assertIsNotNone(refused_after_edit)
