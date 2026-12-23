"""Removing a task's working copy never loses a commit, and a half-removed one is cleared (FOR-368).

A commit made on a detached HEAD is on no branch: the tree's own HEAD is all
that holds it (FOR-F323). A removal that git stopped midway can leave the
``.git`` file naming an administration folder that is gone (FOR-F266).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest import mock

from test_interrupted_builtin_steps import _git
from test_what_follows_a_merge import _AfterAMerge
import test_worktrees
from test_worktrees import git
from foreman.cli.common import describe_kept_worktree
from foreman.cli.worktree import _pruned_lines
from foreman.engine.builtins.done import MarkDoneStep
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.repo.worktrees import (
    WorktreeError,
    WorktreeManager,
    enforce_worktree_limit,
    task_slug,
)
from foreman.runner.process import EngineShutdown
from foreman.services import Services

KEPT = "engine.worktree_kept"


def commit_detached(path: Path, name: str = "stray.txt") -> str:
    """Commit a file in the tree at ``path`` with its HEAD detached; return the commit."""

    git(path, "checkout", "--detach")
    (path / name).write_text("work\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-m", f"feat: {name}")
    return git(path, "rev-parse", "HEAD").stdout.strip()


class AFinishedTasksTreeThatHoldsACommitIsKept(_AfterAMerge):
    def _assert_kept(self, store, task, path: Path, sha: str) -> None:
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "done", stored.blocked_reason)
        self.assertEqual(stored.worktree_path, str(path))
        self.assertEqual(_git(path, "rev-parse", "HEAD").strip(), sha)
        self.assertEqual(self._events(store, task, "engine.worktree_removed"), [])
        [kept] = self._events(store, task, KEPT)
        self.assertEqual(kept.payload["path"], str(path))
        self.assertIn("1 commit on no branch", kept.payload["holds"])
        self.assertIn(sha[:7], kept.payload["holds"])
        # The task says it, wherever it is read.
        for shown in (
            Services(store).tasks.get_task(task.id)["worktree_kept"],
            Services(store).reports.history(task.id)["task"]["worktree_kept"],
        ):
            self.assertEqual((shown["path"], shown["holds"]), (str(path), kept.payload["holds"]))
        self.assertIn(sha[:7], describe_kept_worktree(shown))

    def test_a_commit_on_a_detached_head_survives_the_done_step_and_a_restart(self) -> None:
        store, repo, project, task = self._start()
        real = MarkDoneStep._mark_done
        made: list[tuple[Path, str]] = []

        def commits_first(step, **kwargs):
            path = Path(kwargs["task"].worktree_path)
            made.append((path, commit_detached(path)))
            return real(step, **kwargs)

        with mock.patch.object(MarkDoneStep, "_mark_done", commits_first):
            self._run(store, repo, project)
        [(path, sha)] = made
        self._assert_kept(store, task, path, sha)

        # Said once, however often the engine starts.
        self._run(store, repo, project)
        self._assert_kept(store, task, path, sha)

        # On a branch, nothing is lost with the tree: the next start removes it.
        _git(repo, "branch", "rescued", sha)
        self._run(store, repo, project)
        self.assertFalse(path.exists())
        self.assertIsNone(store.get_task(task.id).worktree_path)
        self.assertIsNone(Services(store).tasks.get_task(task.id)["worktree_kept"])

    def test_a_commit_made_while_the_engine_was_stopped_survives_its_start(self) -> None:
        store, repo, project, task = self._start()
        stop = EngineShutdown("stopped before the removal")
        with mock.patch.object(MarkDoneStep, "_remove_task_worktree", side_effect=stop):
            self._run_until_stopped(store, repo, project)
        path = Path(store.get_task(task.id).worktree_path)
        sha = commit_detached(path)

        for _ in range(2):
            self._run(store, repo, project)
            self._assert_kept(store, task, path, sha)


class _Trees(test_worktrees.WorktreeLimitTests):
    """The setting of ``WorktreeLimitTests``, without its tests."""


for _name in [name for name in dir(_Trees) if name.startswith("test")]:
    setattr(_Trees, _name, None)


class AReclaimKeepsWhatIsOnNoBranch(_Trees):
    def kept_events(self, task) -> list:
        return [e for e in self.store.list_events(task_id=task.id) if e.event_type == KEPT]

    def test_a_reclaim_keeps_a_commit_on_no_branch_of_a_live_and_a_finished_task(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        held = {}
        for name, status in (("live", "in_progress"), ("finished", "done"), ("dropped", "cancelled")):
            task = self.seed_task(name, status=status)
            path = self.make_tree(manager, task)
            held[name] = (task, path, commit_detached(path))
        worktrees = ForemanOrchestrator(self.store).task_worktrees

        for name in ("arriving", "another"):
            worktrees.ensure(project, self.seed_task(name))

        for task, path, sha in held.values():
            with self.subTest(task.id):
                self.assertEqual(git(path, "rev-parse", "HEAD").stdout.strip(), sha)
                self.assertEqual(self.store.get_task(task.id).worktree_path, str(path))
                [kept] = self.kept_events(task)
                self.assertEqual(kept.payload["path"], str(path))
                self.assertIn(sha[:7], kept.payload["holds"])

    def test_a_finished_tasks_uncommitted_file_is_kept_too(self) -> None:
        project = self.project(limit=1)
        task = self.seed_task("finished", status="done")
        path = self.make_tree(WorktreeManager(project), task)
        (path / "mine.txt").write_text("mine\n", encoding="utf-8")

        outcome = enforce_worktree_limit(self.store, project, keep_slug="arriving", in_use=())

        [entry] = outcome.retained_dirty
        self.assertEqual((entry.slug, entry.task_id), ("finished", task.id))
        self.assertIn("mine.txt", entry.holds)
        self.assertTrue((path / "mine.txt").is_file())

    def test_a_prune_keeps_it_and_says_so(self) -> None:
        project = self.project(limit=4)
        manager = WorktreeManager(project)
        task = self.seed_task("finished", status="done")
        path = self.make_tree(manager, task)
        sha = commit_detached(path)
        # One whose task is gone: the project's record says it.
        gone = manager.ensure(self.seed_task("gone"))
        commit_detached(gone, "other.txt")
        self.store.delete_task("gone")

        for _ in range(2):
            result = Services(self.store).worktrees.prune_worktrees(project.id)

        self.assertEqual(result["removed"], [])
        holds = {entry["slug"]: entry["holds"] for entry in result["kept"]}
        self.assertIn(sha[:7], holds["finished"])
        self.assertTrue(path.is_dir() and gone.is_dir())
        self.assertIn(f"  not removed: it holds {holds['finished']}", _pruned_lines(result))
        self.assertEqual(len(self.kept_events(task)), 1)
        said = [e for e in self.store.list_events(project_id="p1") if e.event_type == KEPT and not e.task_id]
        self.assertEqual([e.payload["path"] for e in said], [str(gone)])

        git(self.repo, "branch", "rescued", sha)
        result = Services(self.store).worktrees.prune_worktrees(project.id)
        self.assertEqual([entry["slug"] for entry in result["removed"]], ["finished"])

    def test_a_cancel_and_a_delete_keep_it_and_warn(self) -> None:
        project = self.project(limit=4)
        manager = WorktreeManager(project)
        people = Mutations(self.store, via="cli", actor="olga")
        for act in (people.cancel_task, people.delete_task):
            with self.subTest(act.__name__):
                task = self.seed_task(act.__name__.split("_")[0], status="todo")
                path = self.make_tree(manager, task)
                sha = commit_detached(path)

                removal = act(self.store.get_task(task.id))

                self.assertIsNone(removal.removed_worktree)
                self.assertIn(str(path), removal.warning)
                self.assertIn(sha[:7], removal.warning)
                self.assertTrue(path.is_dir())
        stored = self.store.get_task("cancel")
        self.assertEqual(stored.status, "cancelled")
        self.assertIsNotNone(stored.worktree_path)
        self.assertEqual(len(self.kept_events(stored)), 1)

    def test_a_tree_is_not_moved_off_a_commit_on_no_branch(self) -> None:
        """Checked out back on its branch, the tree would hold the commit no more."""

        manager = WorktreeManager(self.project(limit=4))
        task = self.seed_task("own")
        path = self.make_tree(manager, task)
        sha = commit_detached(path)

        with self.assertRaisesRegex(WorktreeError, sha[:7]):
            manager.ensure(task)
        self.assertEqual(git(path, "rev-parse", "HEAD").stdout.strip(), sha)

        git(path, "branch", "rescued")
        manager.ensure(task)
        self.assertEqual(git(path, "branch", "--show-current").stdout.strip(), "feat/own")

    # --- The .git file names an administration folder that is gone (FOR-F266) ---

    def lose_admin_dir(self, path: Path) -> None:
        shutil.rmtree(self.repo / ".git" / "worktrees" / path.name)
        self.assertTrue((path / ".git").is_file())

    def test_a_removal_git_stopped_midway_is_finished_later(self) -> None:
        """As reported: a folder that cannot be deleted, and git drops the registration."""

        project = self.project(limit=1)
        manager = WorktreeManager(project)
        task = self.seed_task("stuck", status="done")
        path = self.make_tree(manager, task)
        (path / "sub").mkdir()
        (path / "sub" / "file.txt").write_text("x\n", encoding="utf-8")
        git(path, "add", ".")
        git(path, "commit", "-m", "feat: sub")
        (path / "sub").chmod(0o555)
        self.addCleanup(lambda: (path / "sub").is_dir() and (path / "sub").chmod(0o755))
        subprocess.run(["git", "worktree", "remove", "--force", str(path)], cwd=self.repo, capture_output=True)
        self.assertFalse((self.repo / ".git" / "worktrees" / "stuck").exists())
        self.assertTrue(path.is_dir())

        # Still stuck: said as a failure, never as a removal.
        outcome = enforce_worktree_limit(self.store, project, keep_slug="arriving", in_use=())
        self.assertEqual([entry.slug for entry, _ in outcome.failed], ["stuck"])

        (path / "sub").chmod(0o755)
        outcome = enforce_worktree_limit(self.store, project, keep_slug="arriving", in_use=())
        self.assertEqual([entry.slug for entry in outcome.reclaimed], ["stuck"])
        self.assertFalse(path.exists())

    def test_a_tree_whose_admin_folder_is_gone_is_cleared_when_its_branch_has_it_all(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        for status in ("in_progress", "done"):
            with self.subTest(status):
                path = self.make_tree(manager, self.seed_task(f"half-{status}", status=status))
                (path / "README.md").unlink()
                self.lose_admin_dir(path)
                self.assertTrue(manager.is_half_removed(path))
                outcome = enforce_worktree_limit(self.store, project, keep_slug="arriving", in_use=())
                self.assertEqual([entry.path for entry in outcome.reclaimed], [path])
                self.assertFalse(path.exists())

        # Its own task gets it anew.
        task = self.seed_task("own")
        path = self.make_tree(manager, task)
        self.lose_admin_dir(path)
        self.assertEqual(manager.ensure(task), path)
        self.assertEqual(git(path, "status", "--porcelain").stdout, "")

    def test_a_tree_whose_admin_folder_is_gone_is_kept_when_a_file_differs(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        for status in ("in_progress", "done"):
            with self.subTest(status):
                task = self.seed_task(f"half-{status}", status=status)
                path = self.make_tree(manager, task)
                commit_detached(path, "only-here.txt")
                self.lose_admin_dir(path)

                ForemanOrchestrator(self.store).task_worktrees.reclaim_for(
                    project, self.seed_task(f"arriving-{status}"), manager
                )

                self.assertTrue((path / "only-here.txt").is_file())
                [kept] = self.kept_events(task)
                self.assertEqual(kept.payload["path"], str(path))
                self.assertIn("only-here.txt", kept.payload["holds"])
                with self.assertRaisesRegex(WorktreeError, "only-here.txt"):
                    manager.ensure(task)
                self.assertTrue((path / "only-here.txt").is_file())

    def test_a_git_file_that_names_another_repository_is_not_ours_to_clear(self) -> None:
        manager = WorktreeManager(self.project(limit=1))
        path = manager.root / task_slug(self.seed_task("other"))
        path.mkdir(parents=True)
        (path / ".git").write_text("gitdir: /elsewhere/.git/worktrees/other\n", encoding="utf-8")
        self.assertFalse(manager.is_half_removed(path))
