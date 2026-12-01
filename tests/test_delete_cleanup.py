"""Deleting a task or sprint removes its worktrees and frozen keep-refs,
without aborting deletion when git or filesystem cleanup fails (FOR-152).
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from foreman.domain.frozen import Frozen
from foreman.domain.models import Project, Sprint, Task
from foreman.mutations import Mutations
from foreman.repo.frozen import kept_prefix, pin_files
from foreman.repo.git import GitError, keep_object, run_git
from foreman.repo.worktrees import WorktreeError, WorktreeManager
from foreman.services import Services
from foreman.store import ForemanStore

from engine_support import RepoTestCase


def _refs_under(repo_path: Path, prefix: str) -> list[str]:
    result = run_git(repo_path, "for-each-ref", "--format=%(refname)", prefix.rstrip("/") + "/")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


class DeleteCleanupTests(RepoTestCase):
    def _init_repo_with_store(self) -> tuple[Path, Path, ForemanStore, Project, Sprint]:
        repo_path, db_path = self.create_workspace()
        self.git(repo_path, "init")
        self.git(repo_path, "checkout", "-b", "main")
        self.git(repo_path, "config", "user.email", "foreman-tests@example.com")
        self.git(repo_path, "config", "user.name", "Foreman Tests")
        self.write_text(repo_path / ".gitignore", ".foreman/\n")
        self.write_text(repo_path / "README.md", "# Initial\n")
        self.write_text(repo_path / "plan.md", "Original plan\n")
        self.commit_all(repo_path, "chore: initial")

        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project = Project(
            id="proj-del",
            name="Delete Cleanup Project",
            repo_path=str(repo_path),
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-del",
            project_id=project.id,
            title="Sprint Delete",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        return repo_path, db_path, store, project, sprint

    def _prepare_task_with_worktree_and_frozen_refs(
        self,
        repo_path: Path,
        store: ForemanStore,
        project: Project,
        sprint: Sprint,
        *,
        task_id: str,
        branch_name: str,
    ) -> tuple[Task, Path]:
        task = Task(
            id=task_id,
            sprint_id=sprint.id,
            project_id=project.id,
            title=f"Task {task_id}",
            status="todo",
            branch_name=branch_name,
        )
        worktree_path = WorktreeManager(project).ensure(task)
        self.write_text(worktree_path / "plan.md", f"Plan for {task_id}\n")
        self.commit_all(worktree_path, f"feat: {task_id}")
        head = run_git(worktree_path, "rev-parse", "HEAD").stdout.strip()
        task.worktree_path = str(worktree_path)
        pins = pin_files(
            str(repo_path),
            task,
            ["plan.md"],
            ref=head,
            default_branch=project.default_branch,
        )
        task.frozen = Frozen(("plan.md",), head, "plan", pins=pins)
        store.save_task(task)
        return store.get_task(task.id), worktree_path

    def test_delete_task_cleans_up_frozen_keep_refs(self) -> None:
        repo_path, _db_path, store, project, sprint = self._init_repo_with_store()
        task, worktree_path = self._prepare_task_with_worktree_and_frozen_refs(
            repo_path,
            store,
            project,
            sprint,
            task_id="task-del-1",
            branch_name="feat/del-1",
        )
        self.assertTrue(worktree_path.exists())
        self.assertTrue(_refs_under(repo_path, kept_prefix(task.id)))

        removal = Mutations(store, via="cli", actor="alice").delete_task(task)

        self.assertIsNone(removal.warning)
        self.assertIsNone(store.get_task(task.id))
        self.assertFalse(worktree_path.exists())
        self.assertEqual(_refs_under(repo_path, kept_prefix(task.id)), [])

    def test_delete_sprint_cleans_up_task_worktrees_and_frozen_refs(self) -> None:
        repo_path, _db_path, store, project, sprint = self._init_repo_with_store()
        t1, wt1 = self._prepare_task_with_worktree_and_frozen_refs(
            repo_path, store, project, sprint, task_id="task-s1", branch_name="feat/s1"
        )
        t2, wt2 = self._prepare_task_with_worktree_and_frozen_refs(
            repo_path, store, project, sprint, task_id="task-s2", branch_name="feat/s2"
        )
        # Also keep an orphaned frozen ref on a task whose frozen field was cleared.
        t2_head = run_git(wt2, "rev-parse", "HEAD").stdout.strip()
        keep_object(repo_path, f"{kept_prefix(t2.id)}/extra", t2_head)

        removal = Mutations(store, via="dashboard", actor="alice").delete_sprint(sprint)

        self.assertIsNone(removal.warning)
        self.assertEqual(set(removal.removed_worktrees), {str(wt1), str(wt2)})
        self.assertIsNone(store.get_sprint(sprint.id))
        self.assertIsNone(store.get_task(t1.id))
        self.assertIsNone(store.get_task(t2.id))
        self.assertFalse(wt1.exists())
        self.assertFalse(wt2.exists())
        self.assertEqual(_refs_under(repo_path, kept_prefix(t1.id)), [])
        self.assertEqual(_refs_under(repo_path, kept_prefix(t2.id)), [])

    def test_delete_task_completes_and_reports_warning_when_cleanup_fails(self) -> None:
        repo_path, _db_path, store, project, sprint = self._init_repo_with_store()
        task, worktree_path = self._prepare_task_with_worktree_and_frozen_refs(
            repo_path,
            store,
            project,
            sprint,
            task_id="task-fail-del",
            branch_name="feat/fail-del",
        )
        prefix = kept_prefix(task.id)

        with (
            mock.patch.object(
                WorktreeManager,
                "remove_path",
                side_effect=WorktreeError("locked worktree"),
            ),
            mock.patch(
                "foreman.repo.frozen.drop_kept_objects",
                side_effect=GitError("ref lock held"),
            ),
        ):
            payload = Services(store).tasks.delete_task(task.id)

        self.assertEqual(payload["ok"], "deleted")
        self.assertIsNone(store.get_task(task.id))
        warning = payload.get("warning") or ""
        self.assertIn(str(worktree_path), warning)
        self.assertIn(prefix, warning)
        # Leftovers remain in place and are what the warning describes.
        self.assertTrue(worktree_path.exists())
        self.assertTrue(_refs_under(repo_path, prefix))

    def test_delete_sprint_completes_and_reports_warnings_when_cleanup_fails(self) -> None:
        repo_path, _db_path, store, project, sprint = self._init_repo_with_store()
        t1, wt1 = self._prepare_task_with_worktree_and_frozen_refs(
            repo_path, store, project, sprint, task_id="task-sf1", branch_name="feat/sf1"
        )
        t2, wt2 = self._prepare_task_with_worktree_and_frozen_refs(
            repo_path, store, project, sprint, task_id="task-sf2", branch_name="feat/sf2"
        )
        real_remove = WorktreeManager.remove_path
        real_drop = __import__("foreman.repo.frozen", fromlist=["drop_kept_objects"]).drop_kept_objects

        def fail_wt1(self_mgr: WorktreeManager, path: Path) -> None:
            if Path(path) == wt1:
                raise WorktreeError("permission denied on wt1")
            real_remove(self_mgr, path)

        def fail_t2_refs(repo: str | Path, prefix: str) -> int:
            if prefix == kept_prefix(t2.id):
                raise GitError("cannot delete sf2 refs")
            return real_drop(repo, prefix)

        with (
            mock.patch.object(WorktreeManager, "remove_path", fail_wt1),
            mock.patch("foreman.repo.frozen.drop_kept_objects", side_effect=fail_t2_refs),
        ):
            payload = Services(store).sprints.delete_sprint(sprint.id)

        self.assertEqual(payload["ok"], "deleted")
        self.assertIsNone(store.get_sprint(sprint.id))
        self.assertIsNone(store.get_task(t1.id))
        self.assertIsNone(store.get_task(t2.id))
        # Healthy cleanups ran while the failing ones were reported cleanly.
        self.assertFalse(wt2.exists())
        self.assertEqual(_refs_under(repo_path, kept_prefix(t1.id)), [])
        self.assertTrue(wt1.exists())
        self.assertTrue(_refs_under(repo_path, kept_prefix(t2.id)))
        warnings_text = "\n".join(payload.get("warnings", ()))
        self.assertIn(str(wt1), warnings_text)
        self.assertIn(kept_prefix(t2.id), warnings_text)
