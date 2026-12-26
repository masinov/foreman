"""Coverage for the per-task git worktrees Foreman owns.

The engine never checks a branch out in the operator's repository any more.
These tests pin the layout, the create/reuse/remove lifecycle, the refusal
paths, and the pruning policy that keeps the worktree root from growing one
checkout per finished task.
"""

from __future__ import annotations

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from engine_support import SEEDED_CRITERIA, DEV_REPORT, ran_tests, reviewed
from foreman.domain.transitions import move_task
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.errors import OrchestratorError
from foreman.runner.base import AgentEvent, AgentRunConfig
from foreman.repo import worktrees as worktrees_module
from foreman.store import ForemanStore
from foreman.repo.git import is_worktree_clean
from foreman.repo.worktrees import (
    DEFAULT_WORKTREE_ROOT,
    INTEGRATION_WORKTREE_NAME,
    SETUP_MARKER_NAME,
    WorktreeError,
    WorktreeManager,
    enforce_worktree_limit,
    prune_project_worktrees,
    task_slug,
    worktree_root,
)


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {repo}\n{result.stdout}\n{result.stderr}"
        )
    return result


class WorktreeManagerTests(unittest.TestCase):
    """The manager creates, reuses, removes, and lists Foreman-owned trees."""

    def workspace(self, *, ignore_foreman: bool = True) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo = Path(temp_dir.name) / "repo"
        repo.mkdir()
        git(repo, "init")
        git(repo, "checkout", "-b", "main")
        git(repo, "config", "user.email", "worktree-tests@example.com")
        git(repo, "config", "user.name", "Worktree Tests")
        (repo / "README.md").write_text("# repo\n", encoding="utf-8")
        if ignore_foreman:
            (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "chore: initial commit")
        return repo

    def project(self, repo: Path, **settings: object) -> Project:
        return Project(
            id="p1",
            name="Worktrees",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings=dict(settings),
        )

    def task(self, *, task_key: str = "WT-1", branch: str | None = "feat/wt-1") -> Task:
        return Task(
            id="task-1",
            sprint_id="s1",
            project_id="p1",
            title="Implement the thing",
            task_key=task_key,
            branch_name=branch,
        )

    # ── Layout ──────────────────────────────────────────────────────────

    def test_default_root_lives_inside_the_ignored_context_directory(self) -> None:
        repo = self.workspace()
        project = self.project(repo)

        self.assertEqual(worktree_root(project), repo / DEFAULT_WORKTREE_ROOT)
        self.assertEqual(
            WorktreeManager(project).path_for(self.task()), repo / DEFAULT_WORKTREE_ROOT / "WT-1"
        )

    def test_worktree_root_setting_relocates_the_layout(self) -> None:
        repo = self.workspace()
        with tempfile.TemporaryDirectory() as elsewhere:
            project = self.project(repo, worktree_root=elsewhere)
            manager = WorktreeManager(project)

            path = manager.ensure(self.task())

            self.assertEqual(path, Path(elsewhere) / "WT-1")
            self.assertTrue((path / "README.md").is_file())

    def test_slug_prefers_the_task_key_and_never_collides_with_integration(self) -> None:
        self.assertEqual(task_slug(self.task(task_key="FOR-42")), "FOR-42")
        self.assertEqual(task_slug(self.task(task_key="")), "task-1")
        self.assertEqual(
            task_slug(self.task(task_key=INTEGRATION_WORKTREE_NAME)), "task-1"
        )
        self.assertEqual(task_slug(self.task(task_key="feat/odd key")), "feat-odd-key")

    # ── Lifecycle ───────────────────────────────────────────────────────

    def test_ensure_creates_the_branch_from_the_default_branch(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))

        path = manager.ensure(self.task())

        self.assertTrue(path.is_dir())
        self.assertEqual(
            git(path, "branch", "--show-current").stdout.strip(), "feat/wt-1"
        )
        self.assertEqual(
            git(repo, "rev-parse", "feat/wt-1").stdout.strip(),
            git(repo, "rev-parse", "main").stdout.strip(),
        )
        # The operator's checkout is untouched: same branch, same files.
        self.assertEqual(git(repo, "branch", "--show-current").stdout.strip(), "main")

    def test_ensure_reuses_an_existing_worktree_and_its_uncommitted_work(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        task = self.task()

        first = manager.ensure(task)
        (first / "in-progress.txt").write_text("half done\n", encoding="utf-8")

        second = manager.ensure(task)

        self.assertEqual(first, second)
        self.assertTrue((second / "in-progress.txt").is_file())

    def test_ensure_reuses_an_existing_branch_rather_than_recreating_it(self) -> None:
        repo = self.workspace()
        git(repo, "branch", "feat/wt-1")
        git(repo, "checkout", "feat/wt-1")
        (repo / "prior.txt").write_text("prior work\n", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "feat: prior work")
        git(repo, "checkout", "main")

        path = WorktreeManager(self.project(repo)).ensure(self.task())

        self.assertTrue((path / "prior.txt").is_file())

    def test_ensure_works_even_when_the_operator_has_the_branch_checked_out(self) -> None:
        repo = self.workspace()
        git(repo, "checkout", "-b", "feat/wt-1")

        path = WorktreeManager(self.project(repo)).ensure(self.task())

        self.assertEqual(
            git(path, "branch", "--show-current").stdout.strip(), "feat/wt-1"
        )
        # The operator keeps whatever they had checked out.
        self.assertEqual(
            git(repo, "branch", "--show-current").stdout.strip(), "feat/wt-1"
        )

    def test_ensure_without_a_branch_is_refused(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))

        with self.assertRaises(WorktreeError) as caught:
            manager.ensure(self.task(branch=None))
        self.assertIn("no branch name", str(caught.exception))

    def test_ensure_integration_checks_out_the_default_branch(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))

        path = manager.ensure_integration()

        self.assertEqual(path.name, INTEGRATION_WORKTREE_NAME)
        self.assertEqual(git(path, "branch", "--show-current").stdout.strip(), "main")
        self.assertEqual(manager.ensure_integration(), path)

    def test_ensure_integration_aborts_a_merge_a_killed_engine_left_behind(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        path = manager.ensure_integration()
        git(repo, "checkout", "-b", "feat/other")
        (repo / "README.md").write_text("# theirs\n", encoding="utf-8")
        git(repo, "commit", "-am", "feat: theirs")
        (path / "README.md").write_text("# ours\n", encoding="utf-8")
        git(path, "commit", "-am", "feat: ours")
        merge = subprocess.run(
            ["git", "merge", "--no-ff", "feat/other"], cwd=path, capture_output=True
        )
        self.assertNotEqual(merge.returncode, 0)
        self.assertTrue((path / ".git").exists())
        self.assertIn("UU", git(path, "status", "--porcelain").stdout)

        self.assertEqual(manager.ensure_integration(), path)

        self.assertEqual(git(path, "status", "--porcelain").stdout.strip(), "")
        self.assertEqual((path / "README.md").read_text(encoding="utf-8"), "# ours\n")

    def test_ensure_integration_follows_a_commit_made_to_the_default_branch_elsewhere(self) -> None:
        # FOR-F7: a hand commit on main from the main checkout moves the ref
        # under the integration tree; its files go on showing the commit
        # before, which reads as a staged change and blocks every merge.
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        path = manager.ensure_integration()
        (repo / "README.md").write_text("# by hand\n", encoding="utf-8")
        (repo / "notes.md").write_text("added by hand\n", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "docs: a hand commit")
        self.assertFalse(is_worktree_clean(path))

        self.assertEqual(manager.ensure_integration(), path)

        self.assertTrue(is_worktree_clean(path))
        self.assertEqual((path / "README.md").read_text(encoding="utf-8"), "# by hand\n")
        self.assertEqual((path / "notes.md").read_text(encoding="utf-8"), "added by hand\n")

    def test_ensure_integration_leaves_staged_work_that_was_never_committed(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        path = manager.ensure_integration()
        (repo / "README.md").write_text("# by hand\n", encoding="utf-8")
        git(repo, "commit", "-am", "docs: a hand commit")
        (path / "stray.md").write_text("never committed\n", encoding="utf-8")
        git(path, "add", "stray.md")

        manager.ensure_integration()

        self.assertFalse(is_worktree_clean(path))
        self.assertEqual((path / "stray.md").read_text(encoding="utf-8"), "never committed\n")
        self.assertEqual((path / "README.md").read_text(encoding="utf-8"), "# repo\n")

    def test_a_dirty_tree_on_the_wrong_branch_is_reported_not_overwritten(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        task = self.task()
        path = manager.ensure(task)
        git(path, "checkout", "-b", "feat/strayed")
        (path / "README.md").write_text("# unsaved work\n", encoding="utf-8")

        with self.assertRaises(WorktreeError) as caught:
            manager.ensure(task)

        self.assertIn("uncommitted changes", str(caught.exception))
        self.assertEqual((path / "README.md").read_text(encoding="utf-8"), "# unsaved work\n")
        self.assertEqual(git(path, "branch", "--show-current").stdout.strip(), "feat/strayed")

    def test_a_clean_tree_on_the_wrong_branch_is_moved_back(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        task = self.task()
        path = manager.ensure(task)
        git(path, "checkout", "-b", "feat/strayed")

        manager.ensure(task)

        self.assertEqual(git(path, "branch", "--show-current").stdout.strip(), "feat/wt-1")

    def test_remove_deletes_the_tree_and_the_registration(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        task = self.task()
        path = manager.ensure(task)

        self.assertTrue(manager.remove(task))

        self.assertFalse(path.exists())
        self.assertNotIn(str(path), git(repo, "worktree", "list").stdout)
        # The branch survives: only the checkout was disposable.
        self.assertIn("feat/wt-1", git(repo, "branch", "--list").stdout)

    def test_remove_refuses_a_path_outside_the_worktree_root(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))

        with self.assertRaises(WorktreeError) as caught:
            manager.remove_path(repo)
        self.assertIn("outside the Foreman worktree root", str(caught.exception))
        self.assertTrue((repo / "README.md").is_file())

    def test_ensure_recreates_a_worktree_an_operator_deleted_by_hand(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        task = self.task()
        path = manager.ensure(task)
        subprocess.run(["rm", "-rf", str(path)], check=True)

        recreated = manager.ensure(task)

        self.assertEqual(recreated, path)
        self.assertTrue((recreated / "README.md").is_file())

    def test_list_says_that_the_repository_is_gone(self) -> None:
        gone = Path(self.workspace()) / "moved-away"

        with self.assertRaises(WorktreeError) as caught:
            WorktreeManager(self.project(gone)).list()
        self.assertIn(str(gone), str(caught.exception))

    def test_list_reports_task_and_integration_worktrees(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo))
        manager.ensure(self.task())
        manager.ensure_integration()

        entries = manager.list()

        self.assertEqual(
            {(entry.slug, entry.branch, entry.is_integration) for entry in entries},
            {("WT-1", "feat/wt-1", False), (INTEGRATION_WORKTREE_NAME, "main", True)},
        )
        self.assertTrue(all(entry.exists for entry in entries))

    def test_link_paths_are_symlinked_into_every_new_worktree(self) -> None:
        repo = self.workspace()
        (repo / "venv" / "bin").mkdir(parents=True)
        (repo / "venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
        manager = WorktreeManager(self.project(repo, worktree_link_paths=["venv"]))

        path = manager.ensure(self.task())

        self.assertTrue((path / "venv").is_symlink())
        self.assertTrue((path / "venv" / "bin" / "python").is_file())

    def test_link_paths_reject_escaping_the_repository(self) -> None:
        repo = self.workspace()
        # Every setting is validated together, so the bad one is reported as
        # soon as the project's settings are read.
        with self.assertRaises(WorktreeError) as caught:
            WorktreeManager(self.project(repo, worktree_link_paths=["../secrets"])).ensure(
                self.task()
            )
        self.assertIn("relative path inside", str(caught.exception))

    # ── Preflight ───────────────────────────────────────────────────────

    def test_preflight_passes_when_the_context_directory_is_ignored(self) -> None:
        WorktreeManager(self.project(self.workspace())).preflight()

    def test_preflight_refuses_a_root_git_would_commit(self) -> None:
        repo = self.workspace(ignore_foreman=False)
        manager = WorktreeManager(self.project(repo))

        with self.assertRaises(WorktreeError) as caught:
            manager.preflight()
        message = str(caught.exception)
        self.assertIn("does not ignore", message)
        self.assertIn(".gitignore", message)

    def test_preflight_refuses_a_worktree_root_at_the_repository_root(self) -> None:
        repo = self.workspace()
        manager = WorktreeManager(self.project(repo, worktree_root=str(repo)))

        with self.assertRaises(WorktreeError):
            manager.preflight()

    def test_preflight_is_a_no_op_outside_a_git_repository(self) -> None:
        with tempfile.TemporaryDirectory() as plain:
            manager = WorktreeManager(self.project(Path(plain)))
            manager.preflight()
            self.assertFalse(manager.is_git_repository())


class WorktreePruningTests(unittest.TestCase):
    """`prune` keeps live tasks and the integration tree, drops everything else."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init")
        git(self.repo, "checkout", "-b", "main")
        git(self.repo, "config", "user.email", "worktree-tests@example.com")
        git(self.repo, "config", "user.name", "Worktree Tests")
        (self.repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# repo\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "chore: initial commit")

        self.store = ForemanStore(self.new_database())
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = Project(
            id="p1",
            name="Worktrees",
            repo_path=str(self.repo),
            workflow_id="development",
            default_branch="main",
        )
        self.store.save_project(self.project)
        self.store.save_sprint(
            Sprint(id="s1", project_id="p1", title="S", status="active")
        )

    def seed_task(self, task_id: str, status: str) -> Task:
        task = Task(
            id=task_id,
            sprint_id="s1",
            project_id="p1",
            title=task_id,
            status=status,
            branch_name=f"feat/{task_id}",
        )
        self.store.save_task(task)
        return task

    def test_prune_never_deletes_a_directory_that_is_not_a_worktree(self) -> None:
        """The root is a setting; a wrong value must not delete other files."""

        shared = Path(self.repo).parent / "shared"
        (shared / "precious").mkdir(parents=True)
        (shared / "precious" / "notes.txt").write_text("keep me\n", encoding="utf-8")
        self.project.settings = {"worktree_root": str(shared)}
        self.store.save_project(self.project)
        manager = WorktreeManager(self.project)
        finished_path = manager.ensure(self.seed_task("finished", "done"))

        removed, kept = prune_project_worktrees(self.store, self.project)

        self.assertEqual([entry.slug for entry in removed], [finished_path.name])
        self.assertFalse(finished_path.exists())
        self.assertTrue((shared / "precious" / "notes.txt").is_file())
        stray = next(entry for entry in kept if entry.slug == "precious")
        self.assertFalse(stray.owned)
        self.assertFalse(manager.remove_path(shared / "precious"))
        self.assertTrue((shared / "precious").is_dir())

    def test_the_worktree_root_itself_is_never_removed(self) -> None:
        manager = WorktreeManager(self.project)
        manager.ensure(self.seed_task("live", "in_progress"))
        with self.assertRaises(WorktreeError):
            manager.remove_path(manager.root)
        self.assertTrue(manager.root.is_dir())

    def test_a_tree_whose_registration_was_lost_is_still_recognised(self) -> None:
        manager = WorktreeManager(self.project)
        path = manager.ensure(self.seed_task("finished", "done"))
        admin = Path(self.repo) / ".git" / "worktrees" / path.name
        (admin / "gitdir").unlink()  # git no longer lists the tree
        self.assertTrue(manager.is_owned(path))

        removed, _ = prune_project_worktrees(self.store, self.project)

        self.assertIn(path.name, [entry.slug for entry in removed])
        self.assertFalse(path.exists())

    def test_prune_removes_finished_tasks_and_keeps_live_ones(self) -> None:
        manager = WorktreeManager(self.project)
        live = self.seed_task("live", "in_progress")
        finished = self.seed_task("finished", "done")
        cancelled = self.seed_task("cancelled", "cancelled")
        live_path = manager.ensure(live)
        finished_path = manager.ensure(finished)
        cancelled_path = manager.ensure(cancelled)
        integration_path = manager.ensure_integration()

        removed, kept = prune_project_worktrees(self.store, self.project)

        self.assertEqual(
            sorted(entry.slug for entry in removed),
            sorted([task_slug(finished), task_slug(cancelled)]),
        )
        self.assertEqual(
            sorted(entry.slug for entry in kept),
            sorted([task_slug(live), INTEGRATION_WORKTREE_NAME]),
        )
        self.assertFalse(finished_path.exists())
        self.assertFalse(cancelled_path.exists())
        self.assertTrue(live_path.is_dir())
        self.assertTrue(integration_path.is_dir())

    def test_prune_keeps_the_sandbox_of_a_live_task(self) -> None:
        # A review may be running in it (ADR-0041, run scope).
        manager = WorktreeManager(self.project)
        live = self.seed_task("live", "in_progress")
        finished = self.seed_task("finished", "done")
        manager.ensure(live)
        manager.ensure(finished)
        with manager.sandbox(live) as live_box, manager.sandbox(finished) as finished_box:
            removed, kept = prune_project_worktrees(self.store, self.project)
            self.assertTrue(live_box.path.is_dir())
            self.assertIn(live_box.path.name, {entry.slug for entry in kept})
            self.assertIn(finished_box.path.name, {entry.slug for entry in removed})

    def test_prune_removes_a_directory_no_task_claims(self) -> None:
        manager = WorktreeManager(self.project)
        orphan = self.seed_task("orphan", "in_progress")
        orphan_path = manager.ensure(orphan)
        self.store.delete_task(orphan.id)

        removed, _ = prune_project_worktrees(self.store, self.project)

        self.assertEqual([entry.slug for entry in removed], [task_slug(orphan)])
        self.assertFalse(orphan_path.exists())

    def test_prune_drops_registrations_for_directories_that_are_gone(self) -> None:
        manager = WorktreeManager(self.project)
        task = self.seed_task("vanished", "in_progress")
        path = manager.ensure(task)
        subprocess.run(["rm", "-rf", str(path)], check=True)

        prune_project_worktrees(self.store, self.project)

        self.assertNotIn(str(path), git(self.repo, "worktree", "list").stdout)


class WorktreeSetupCommandTests(unittest.TestCase):
    """`worktree_setup_command` gives each tree its own environment, once."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.repo = Path(temp_dir.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init")
        git(self.repo, "checkout", "-b", "main")
        git(self.repo, "config", "user.email", "worktree-tests@example.com")
        git(self.repo, "config", "user.name", "Worktree Tests")
        (self.repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# repo\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "chore: initial commit")

    def project(self, **settings: object) -> Project:
        return Project(
            id="p1",
            name="Worktrees",
            repo_path=str(self.repo),
            workflow_id="development",
            default_branch="main",
            settings=dict(settings),
        )

    def task(self, task_id: str = "task-1") -> Task:
        return Task(
            id=task_id,
            sprint_id="s1",
            project_id="p1",
            title=task_id,
            task_key=task_id.upper(),
            branch_name=f"feat/{task_id}",
        )

    def test_setup_command_runs_inside_the_new_worktree(self) -> None:
        project = self.project(
            worktree_setup_command="printf 'env' > .git-ignored-env.txt"
        )
        manager = WorktreeManager(project)

        path = manager.ensure(self.task())

        self.assertEqual(
            (path / ".git-ignored-env.txt").read_text(encoding="utf-8"), "env"
        )
        # The operator's checkout must not be provisioned as a side effect.
        self.assertFalse((self.repo / ".git-ignored-env.txt").exists())

    def test_setup_command_sees_the_repo_and_worktree_paths(self) -> None:
        project = self.project(
            worktree_setup_command=(
                'printf "%s\n%s\n%s" "$FOREMAN_REPO_PATH" "$FOREMAN_WORKTREE_PATH" '
                '"$FOREMAN_WORKTREE_BRANCH" > paths.txt'
            )
        )
        manager = WorktreeManager(project)

        path = manager.ensure(self.task())

        self.assertEqual(
            (path / "paths.txt").read_text(encoding="utf-8").splitlines(),
            [str(self.repo), str(path), "feat/task-1"],
        )

    def test_setup_command_does_not_get_foreman_db(self) -> None:
        """It runs the branch's code: run there, FOREMAN_DB would reach the live database."""

        project = self.project(
            worktree_setup_command=(
                'printf "%s %s %s" "${FOREMAN_DB-unset}" "${FOREMAN_DATABASE_URL-unset}" '
                '"${FOREMAN_DASHBOARD_DB_PATH-unset}" > db.txt'
            )
        )
        live = "postgresql://foreman:live-password@live.example/foreman"
        names = ("FOREMAN_DB", "FOREMAN_DATABASE_URL", "FOREMAN_DASHBOARD_DB_PATH")
        with mock.patch.dict(os.environ, dict.fromkeys(names, live)):
            path = WorktreeManager(project).ensure(self.task())

        self.assertEqual((path / "db.txt").read_text(encoding="utf-8"), "unset unset unset")

    def test_setup_command_carries_the_mark_of_an_agents_step_wherever_a_task_tree_is_prepared(self) -> None:
        """FOR-357: it runs the branch's code, in a new tree, a changed command's and one made again."""

        def project(name: str) -> Project:
            return self.project(
                worktree_setup_command=f'printf "%s" "${{FOREMAN_AGENT_STEP-none}}" > {name}.txt'
            )

        def mark(name: str) -> str:
            return (path / f"{name}.txt").read_text(encoding="utf-8")

        task = self.task()
        path = WorktreeManager(project("new")).ensure(task)
        self.assertEqual(mark("new"), "1")

        self.assertEqual(WorktreeManager(project("changed")).ensure(task), path)
        self.assertEqual(mark("changed"), "1")

        shutil.rmtree(path)
        self.assertEqual(WorktreeManager(project("again")).ensure(task), path)
        self.assertEqual(mark("again"), "1")
        self.assertFalse((path / "new.txt").exists())
        self.assertNotIn("FOREMAN_AGENT_STEP", os.environ)

    def test_setup_marker_lives_outside_the_tree_so_it_stays_clean(self) -> None:
        """A marker inside the tree would be untracked and block the merge."""

        project = self.project(worktree_setup_command="true")
        manager = WorktreeManager(project)

        path = manager.ensure(self.task())

        self.assertTrue(is_worktree_clean(path))
        marker = manager.admin_dir(path) / SETUP_MARKER_NAME
        self.assertTrue(marker.is_file())

    def test_setup_command_runs_once_and_is_skipped_on_reuse(self) -> None:
        project = self.project(
            worktree_setup_command="printf 'x' >> $FOREMAN_REPO_PATH/setup-log.txt"
        )
        manager = WorktreeManager(project)
        task = self.task()

        manager.ensure(task)
        manager.ensure(task)
        manager.ensure(task)

        log = (self.repo / "setup-log.txt").read_text(encoding="utf-8")
        self.assertEqual(log, "x")

    def test_changing_the_command_reprovisions_the_tree(self) -> None:
        first = self.project(worktree_setup_command="printf 'one' > marker.txt")
        task = self.task()
        path = WorktreeManager(first).ensure(task)
        self.assertEqual((path / "marker.txt").read_text(encoding="utf-8"), "one")

        second = self.project(worktree_setup_command="printf 'two' > marker.txt")
        WorktreeManager(second).ensure(task)

        self.assertEqual((path / "marker.txt").read_text(encoding="utf-8"), "two")

    def test_clearing_the_command_drops_the_marker(self) -> None:
        project = self.project(worktree_setup_command="true")
        manager = WorktreeManager(project)
        task = self.task()
        path = manager.ensure(task)
        marker = manager.admin_dir(path) / SETUP_MARKER_NAME
        self.assertTrue(marker.is_file())

        WorktreeManager(self.project()).ensure(task)

        self.assertFalse(marker.exists())

    def test_a_failing_setup_command_fails_the_worktree(self) -> None:
        project = self.project(
            worktree_setup_command="echo 'no interpreter here' >&2; exit 3"
        )
        manager = WorktreeManager(project)

        with self.assertRaises(WorktreeError) as caught:
            manager.ensure(self.task())

        message = str(caught.exception)
        self.assertIn("exit code 3", message)
        self.assertIn("no interpreter here", message)

    def test_a_failed_setup_is_retried_on_the_next_visit(self) -> None:
        """No marker is written on failure, so the tree is not left unprovisioned."""

        flag = self.repo / "fail-flag"
        flag.write_text("fail\n", encoding="utf-8")
        project = self.project(
            worktree_setup_command=(
                f'if [ -f "{flag}" ]; then rm "{flag}"; exit 1; fi; printf ok > done.txt'
            )
        )
        manager = WorktreeManager(project)
        task = self.task()

        with self.assertRaises(WorktreeError):
            manager.ensure(task)

        path = manager.ensure(task)
        self.assertEqual((path / "done.txt").read_text(encoding="utf-8"), "ok")

    def test_setup_command_honours_its_timeout(self) -> None:
        project = self.project(
            worktree_setup_command="sleep 30",
            worktree_setup_timeout_seconds=1,
        )
        manager = WorktreeManager(project)

        with self.assertRaises(WorktreeError) as caught:
            manager.ensure(self.task())

        self.assertIn("timed out", str(caught.exception))

    def test_the_integration_tree_is_not_provisioned(self) -> None:
        """Only `_builtin:merge` works there, and it runs git and nothing else."""

        project = self.project(
            worktree_setup_command="printf 'x' > provisioned.txt"
        )
        manager = WorktreeManager(project)

        integration = manager.ensure_integration()

        self.assertTrue(integration.is_dir())
        self.assertFalse((integration / "provisioned.txt").exists())

    def test_no_setup_command_leaves_the_tree_alone(self) -> None:
        manager = WorktreeManager(self.project())

        path = manager.ensure(self.task())

        self.assertTrue(path.is_dir())
        self.assertIsNone(
            _read_optional(manager.admin_dir(path) / SETUP_MARKER_NAME)
        )


def _read_optional(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


class WorktreeLimitTests(unittest.TestCase):
    """`max_live_worktrees` bounds disk use without destroying unmerged work."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init")
        git(self.repo, "checkout", "-b", "main")
        git(self.repo, "config", "user.email", "worktree-tests@example.com")
        git(self.repo, "config", "user.name", "Worktree Tests")
        (self.repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# repo\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "chore: initial commit")

        self.store = ForemanStore(self.new_database())
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.store.save_project(
            Project(
                id="p1",
                name="Worktrees",
                repo_path=str(self.repo),
                workflow_id="development",
                default_branch="main",
            )
        )
        self.store.save_sprint(
            Sprint(id="s1", project_id="p1", title="S", status="active")
        )

    def project(self, limit: int) -> Project:
        project = self.store.get_project("p1")
        project.settings = {"max_live_worktrees": limit}
        self.store.save_project(project)
        return project

    def seed_task(self, task_id: str, status: str = "in_progress") -> Task:
        task = Task(
            id=task_id,
            sprint_id="s1",
            project_id="p1",
            title=task_id,
            # Explicit so the slug is the readable name in assertions; the
            # store would otherwise mint one, and the slug follows the key.
            task_key=task_id,
            status=status,
            branch_name=f"feat/{task_id}",
        )
        self.store.save_task(task)
        return task

    def make_tree(self, manager: WorktreeManager, task: Task) -> Path:
        path = manager.ensure(task)
        task.worktree_path = str(path)
        self.store.save_task(task)
        return path

    def test_the_oldest_clean_tree_is_reclaimed_to_make_room(self) -> None:
        project = self.project(limit=2)
        manager = WorktreeManager(project)
        oldest = self.make_tree(manager, self.seed_task("oldest"))
        newer = self.make_tree(manager, self.seed_task("newer"))
        # `last_used_at` reads the tree's git index mtime; age them explicitly
        # rather than relying on the resolution of two adjacent creations.
        _age(manager, oldest, seconds=600)
        _age(manager, newer, seconds=60)
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store, project, keep_slug=task_slug(arriving), in_use=()
        )

        self.assertEqual([entry.slug for entry in outcome.reclaimed], ["oldest"])
        self.assertFalse(oldest.exists())
        self.assertTrue(newer.is_dir())
        self.assertFalse(outcome.over_limit)

    def test_a_reclaimed_task_forgets_its_path_but_keeps_its_branch(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        victim = self.seed_task("victim")
        self.make_tree(manager, victim)
        arriving = self.seed_task("arriving")

        enforce_worktree_limit(
            self.store, project, keep_slug=task_slug(arriving), in_use=()
        )

        reloaded = self.store.get_task(victim.id)
        self.assertIsNone(reloaded.worktree_path)
        self.assertEqual(reloaded.branch_name, "feat/victim")
        self.assertIn("feat/victim", git(self.repo, "branch", "--list").stdout)

    def test_a_dirty_tree_is_never_reclaimed(self) -> None:
        """Uncommitted work is not on the branch; reclaiming would destroy it."""

        project = self.project(limit=1)
        manager = WorktreeManager(project)
        paused = self.seed_task("paused")
        paused_path = self.make_tree(manager, paused)
        (paused_path / "half-done.py").write_text("work in progress\n", encoding="utf-8")
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store, project, keep_slug=task_slug(arriving), in_use=()
        )

        self.assertEqual(outcome.reclaimed, ())
        self.assertEqual([entry.slug for entry in outcome.retained_dirty], ["paused"])
        self.assertTrue(outcome.over_limit)
        self.assertEqual(
            (paused_path / "half-done.py").read_text(encoding="utf-8"),
            "work in progress\n",
        )

    def test_finished_tasks_are_reclaimed_before_live_ones(self) -> None:
        project = self.project(limit=2)
        manager = WorktreeManager(project)
        done = self.seed_task("finished", status="done")
        done_path = self.make_tree(manager, done)
        live = self.seed_task("live")
        live_path = self.make_tree(manager, live)
        # The live tree is older, but a finished task's tree is worth less.
        _age(manager, live_path, seconds=600)
        _age(manager, done_path, seconds=1)
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store, project, keep_slug=task_slug(arriving), in_use=()
        )

        self.assertEqual([entry.slug for entry in outcome.reclaimed], ["finished"])
        self.assertFalse(done_path.exists())
        self.assertTrue(live_path.is_dir())

    def test_the_integration_tree_is_never_reclaimed(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        integration = manager.ensure_integration()
        self.make_tree(manager, self.seed_task("older"))
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store, project, keep_slug=task_slug(arriving), in_use=()
        )

        self.assertNotIn(
            INTEGRATION_WORKTREE_NAME, [entry.slug for entry in outcome.reclaimed]
        )
        self.assertTrue(integration.is_dir())

    def test_the_arriving_task_own_tree_is_never_reclaimed(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        resuming = self.seed_task("resuming")
        path = self.make_tree(manager, resuming)

        outcome = enforce_worktree_limit(
            self.store, project, keep_slug=task_slug(resuming), in_use=()
        )

        self.assertEqual(outcome.reclaimed, ())
        self.assertTrue(path.is_dir())

    def test_a_zero_limit_disables_the_cap(self) -> None:
        project = self.project(limit=0)
        manager = WorktreeManager(project)
        for name in ("a", "b", "c"):
            self.make_tree(manager, self.seed_task(name))
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store, project, keep_slug=task_slug(arriving), in_use=()
        )

        self.assertEqual(outcome.reclaimed, ())
        self.assertFalse(outcome.over_limit)
        self.assertEqual(outcome.live_before, 3)

    def test_the_engine_enforces_the_cap_when_it_makes_a_worktree(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        victim = self.seed_task("victim")
        victim_path = self.make_tree(manager, victim)
        arriving = self.seed_task("arriving")

        orchestrator = ForemanOrchestrator(self.store)
        path = orchestrator.task_worktrees.ensure(project, arriving)

        self.assertTrue(path.is_dir())
        self.assertFalse(victim_path.exists())
        reclaimed = [
            event
            for event in self.store.list_events(project_id="p1")
            if event.event_type == "engine.worktrees_reclaimed"
        ]
        self.assertEqual(len(reclaimed), 1)
        # The project's record: another task's tree went, not this task's
        # step (ADR-0037). It names the task that needed the room.
        self.assertEqual((reclaimed[0].run_id, reclaimed[0].task_id), (None, None))
        self.assertEqual(reclaimed[0].payload["for_task_id"], arriving.id)
        self.assertEqual(self.store.list_runs(task_id=arriving.id), [])

    # --- A tree that is gone by the time it is looked at (FOR-299) --------------
    # With several tasks at once, another task removes its own tree when it
    # ends, at any moment. Reclaim lists the trees, sorts them by when each
    # was last used, checks each is clean and removes it: a tree gone between
    # the listing and any of those is skipped, never reclaimed and never an
    # error (it blocked the task that was starting before).

    def manager_removing_after_listing(self, project: Project, *paths: Path) -> WorktreeManager:
        """A manager whose listing is taken while ``paths`` exist, and which then removes them."""

        class RemovedAfterListing(WorktreeManager):
            def list(inner):  # noqa: N805
                listed = super().list()
                for path in paths:
                    shutil.rmtree(path)
                return listed

        return RemovedAfterListing(project)

    def test_a_tree_removed_after_the_listing_is_skipped_not_reclaimed_nor_an_error(self) -> None:
        project = self.project(limit=2)
        manager = WorktreeManager(project)
        ended = self.seed_task("ended")
        ended_path = self.make_tree(manager, ended)
        other_path = self.make_tree(manager, self.seed_task("other"))
        # The tree that goes is the oldest: the sort reads it, then the reclaim.
        _age(manager, ended_path, seconds=600)
        _age(manager, other_path, seconds=60)
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store,
            project,
            keep_slug=task_slug(arriving),
            in_use=(),
            manager=self.manager_removing_after_listing(project, ended_path),
        )

        # It was there when listed; gone, it makes the room, and nothing else goes.
        self.assertEqual(outcome.live_before, 2)
        self.assertEqual(outcome.reclaimed, ())
        self.assertEqual(outcome.retained_dirty, ())
        self.assertFalse(outcome.over_limit)
        self.assertTrue(other_path.is_dir())
        # Its task's path is not the reclaim's to forget.
        self.assertEqual(self.store.get_task(ended.id).worktree_path, str(ended_path))

    def test_a_finished_task_s_tree_removed_after_the_listing_is_skipped(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        done = self.seed_task("finished", status="done")
        done_path = self.make_tree(manager, done)
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store,
            project,
            keep_slug=task_slug(arriving),
            in_use=(),
            manager=self.manager_removing_after_listing(project, done_path),
        )

        self.assertEqual(outcome.reclaimed, ())
        self.assertFalse(outcome.over_limit)
        self.assertEqual(self.store.get_task(done.id).worktree_path, str(done_path))

    def test_a_tree_removed_while_it_is_checked_for_uncommitted_work_is_skipped(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        going = self.seed_task("going")
        going_path = self.make_tree(manager, going)
        arriving = self.seed_task("arriving")

        def removed_then_checked(path):
            shutil.rmtree(going_path)
            return is_worktree_clean(path)

        with mock.patch("foreman.repo.worktrees.is_worktree_clean", side_effect=removed_then_checked):
            outcome = enforce_worktree_limit(
                self.store, project, keep_slug=task_slug(arriving), in_use=()
            )

        self.assertEqual(outcome.reclaimed, ())
        self.assertEqual(outcome.retained_dirty, ())
        self.assertFalse(outcome.over_limit)
        self.assertEqual(self.store.get_task(going.id).worktree_path, str(going_path))

    def test_a_tree_that_is_gone_has_no_admin_dir_and_sorts_as_the_oldest(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        path = self.make_tree(manager, self.seed_task("gone"))
        shutil.rmtree(path)

        self.assertIsNone(manager.admin_dir(path))
        self.assertEqual(manager.last_used_at(path), 0.0)

    # --- A tree that is half removed, or that git cannot read (FOR-329) ---------
    # `git worktree remove` deletes in directory order, so `.git` can be gone
    # while the folder remains. git fails in such a folder when the root is
    # outside the repository, and answers for the operator's checkout when it
    # is inside.

    def outside_project(self, limit: int) -> Project:
        """A project whose worktree root is outside its repository."""

        project = self.project(limit)
        project.settings["worktree_root"] = str(self.repo.parent / "trees")
        self.store.save_project(project)
        return project

    def half_remove(self, path: Path) -> None:
        (path / ".git").unlink()
        (path / "README.md").unlink()
        self.assertTrue((path / ".gitignore").is_file())

    def reclaim_failures(self) -> list[dict]:
        return [
            event.payload
            for event in self.store.list_events(project_id="p1")
            if event.event_type == "engine.worktree_reclaim_failed"
        ]

    def test_a_half_removed_tree_does_not_block_a_starting_task_and_is_cleared(self) -> None:
        for make_project in (self.project, self.outside_project):
            with self.subTest(make_project.__name__):
                project = make_project(limit=1)
                name = make_project.__name__
                half = self.seed_task(f"half-{name}")
                half_path = self.make_tree(WorktreeManager(project), half)
                self.half_remove(half_path)
                arriving = self.seed_task(f"arriving-{name}")

                path = ForemanOrchestrator(self.store).task_worktrees.ensure(project, arriving)

                self.assertTrue((path / "README.md").is_file())
                self.assertFalse(half_path.exists())
                self.assertIsNone(self.store.get_task(half.id).worktree_path)
                self.assertEqual(self.reclaim_failures(), [])
                WorktreeManager(project).remove(arriving)

    def test_a_half_removed_tree_goes_before_an_older_whole_one(self) -> None:
        project = self.project(limit=2)
        manager = WorktreeManager(project)
        older = self.make_tree(manager, self.seed_task("older"))
        _age(manager, older, seconds=600)
        half = self.make_tree(manager, self.seed_task("half"))
        self.half_remove(half)

        # git would answer for the operator's checkout here.
        self.assertIsNone(manager.admin_dir(half))
        outcome = enforce_worktree_limit(self.store, project, keep_slug="arriving", in_use=())

        self.assertEqual([entry.slug for entry in outcome.reclaimed], ["half"])
        self.assertTrue(older.is_dir())

    def test_a_half_removed_tree_that_lost_its_registration_is_still_cleared(self) -> None:
        """Every `git worktree prune` drops it, the reclaim's own included."""

        project = self.outside_project(limit=1)
        manager = WorktreeManager(project)
        paths = [self.make_tree(manager, self.seed_task(name)) for name in ("one", "two")]
        paths.append(self.make_tree(manager, self.seed_task("three", status="done")))
        for path in paths:
            self.half_remove(path)
        manager.prune_registrations()
        stranger = manager.root / "stranger"
        stranger.mkdir()
        (stranger / "README.md").write_text("# repo\n", encoding="utf-8")

        outcome = enforce_worktree_limit(self.store, project, keep_slug="arriving", in_use=())

        self.assertEqual({e.slug for e in outcome.reclaimed}, {"one", "two", "three"})
        self.assertFalse(any(path.exists() for path in paths))
        # A folder at no task's path is somebody else's.
        self.assertTrue(stranger.is_dir())

    def test_several_registered_half_removed_trees_are_cleared_in_one_go(self) -> None:
        project = self.outside_project(limit=1)
        manager = WorktreeManager(project)
        paths = [
            self.make_tree(manager, self.seed_task(name, status="done")) for name in ("one", "two")
        ]
        for path in paths:
            self.half_remove(path)

        outcome = enforce_worktree_limit(self.store, project, keep_slug="arriving", in_use=())

        self.assertEqual([e.slug for e in outcome.reclaimed], ["one", "two"])
        self.assertEqual(outcome.failed, ())
        self.assertFalse(any(path.exists() for path in paths))

    def test_a_tree_without_its_git_file_that_holds_work_is_kept(self) -> None:
        for change in ("new.py", "README.md"):
            with self.subTest(change):
                project = self.project(limit=1)
                manager = WorktreeManager(project)
                task = self.seed_task(f"work-{change[:3]}")
                path = self.make_tree(manager, task)
                (path / ".git").unlink()
                (path / change).write_text("work\n", encoding="utf-8")

                outcome = enforce_worktree_limit(
                    self.store, project, keep_slug="arriving", in_use=()
                )

                self.assertEqual([e.slug for e in outcome.retained_dirty], [task_slug(task)])
                self.assertEqual((path / change).read_text(encoding="utf-8"), "work\n")
                # Its own task is told which file keeps the folder there.
                with self.assertRaisesRegex(WorktreeError, change):
                    manager.ensure(task)
                self.assertTrue((path / change).is_file())
                shutil.rmtree(path)

    def test_a_task_whose_own_tree_is_half_removed_gets_it_anew(self) -> None:
        project = self.outside_project(limit=4)
        manager = WorktreeManager(project)
        task = self.seed_task("resuming")
        path = self.make_tree(manager, task)
        (path / "work.py").write_text("work\n", encoding="utf-8")
        (path / "sub").mkdir()
        (path / "sub" / ".gitignore").write_text("build/\n", encoding="utf-8")
        git(path, "add", ".")
        git(path, "commit", "-m", "feat: work")
        # Ignored files left behind are no work, though what ignores them is gone.
        for ignored in (".foreman", "sub/build"):
            (path / ignored).mkdir()
            (path / ignored / "file").write_text("x\n", encoding="utf-8")
        self.half_remove(path)
        (path / ".gitignore").unlink()
        (path / "sub" / ".gitignore").unlink()

        self.assertEqual(manager.ensure(task), path)

        self.assertEqual((path / "work.py").read_text(encoding="utf-8"), "work\n")
        self.assertFalse((path / "sub" / "build").exists())
        self.assertEqual(git(path, "status", "--porcelain").stdout, "")

    def test_a_tree_still_there_whose_check_fails_is_an_error_and_the_next_is_tried(self) -> None:
        project = self.outside_project(limit=2)
        manager = WorktreeManager(project)
        broken = self.seed_task("broken")
        broken_path = self.make_tree(manager, broken)
        (broken_path / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        os.utime(broken_path, (1, 1))
        idle_path = self.make_tree(manager, self.seed_task("idle"))
        arriving = self.seed_task("arriving")

        path = ForemanOrchestrator(self.store).task_worktrees.ensure(project, arriving)

        self.assertTrue(path.is_dir())
        self.assertTrue(broken_path.is_dir())
        self.assertFalse(idle_path.exists())
        self.assertEqual(self.store.get_task(broken.id).worktree_path, str(broken_path))
        [failure] = self.reclaim_failures()
        self.assertEqual((failure["worktree"], failure["for_task_id"]), ("broken", arriving.id))
        self.assertIn("git status", failure["error"])

    def test_a_reclaim_that_cannot_run_git_is_recorded_and_the_task_gets_its_tree(self) -> None:
        project = self.project(limit=1)
        self.make_tree(WorktreeManager(project), self.seed_task("idle"))
        arriving = self.seed_task("arriving")
        worktrees = ForemanOrchestrator(self.store).task_worktrees

        with mock.patch.object(
            WorktreeManager, "list", side_effect=OSError(24, "Too many open files")
        ):
            path = worktrees.ensure(project, arriving)

        self.assertTrue(path.is_dir())
        [failure] = self.reclaim_failures()
        self.assertIn("Too many open files", failure["error"])

    def test_git_that_cannot_start_does_not_read_as_a_tree_never_set_up(self) -> None:
        project = self.project(limit=0)
        project.settings["worktree_setup_command"] = "echo ran >> \"$FOREMAN_REPO_PATH/.foreman/ran\""
        manager = WorktreeManager(project)
        task = self.seed_task("own")
        path = manager.ensure(task)
        real = worktrees_module.run_git

        def cannot_start(repo_path, *args, **kwargs):
            if "--absolute-git-dir" in args:
                raise OSError(24, "Too many open files")
            return real(repo_path, *args, **kwargs)

        with mock.patch("foreman.repo.worktrees.run_git", side_effect=cannot_start):
            with self.assertRaisesRegex(WorktreeError, "Too many open files"):
                manager.ensure(task)

        self.assertEqual((self.repo / ".foreman" / "ran").read_text(encoding="utf-8"), "ran\n")
        self.assertTrue(path.is_dir())

    def lease(self, task: Task, *, seconds: float = 300.0) -> None:
        lease = self.store.acquire_lease(
            project_id="p1",
            resource_type="task",
            resource_id=task.id,
            holder_id=f"engine-{task.id}",
            lease_token=f"token-{task.id}",
            duration_seconds=seconds,
        )
        self.assertIsNotNone(lease)

    def test_the_engine_spares_the_clean_trees_of_leased_tasks(self) -> None:
        """Two tasks running at once keep their trees when a third starts (ADR-0051)."""

        project = self.project(limit=2)
        manager = WorktreeManager(project)
        first = self.seed_task("first")
        second = self.seed_task("second")
        first_path = self.make_tree(manager, first)
        second_path = self.make_tree(manager, second)
        _age(manager, first_path, seconds=600)
        _age(manager, second_path, seconds=60)
        self.lease(first)
        self.lease(second)
        self.assertTrue(is_worktree_clean(first_path))
        self.assertTrue(is_worktree_clean(second_path))
        arriving = self.seed_task("arriving")

        orchestrator = ForemanOrchestrator(self.store)
        path = orchestrator.task_worktrees.ensure(project, arriving)

        self.assertTrue(path.is_dir())
        self.assertTrue(first_path.is_dir())
        self.assertTrue(second_path.is_dir())
        events = [
            event.event_type for event in self.store.list_events(project_id="p1")
        ]
        self.assertNotIn("engine.worktrees_reclaimed", events)
        exceeded = [
            event
            for event in self.store.list_events(project_id="p1")
            if event.event_type == "engine.worktree_limit_exceeded"
        ]
        self.assertEqual(len(exceeded), 1)
        payload = exceeded[0].payload
        self.assertEqual(payload["limit"], 2)
        self.assertEqual(payload["live_after"], 3)
        self.assertEqual(payload["retained_dirty"], [])
        self.assertEqual(sorted(payload["retained_in_use"]), ["first", "second"])
        self.assertEqual(payload["for_task_id"], arriving.id)
        self.assertEqual(self.store.get_task(first.id).worktree_path, str(first_path))

    def test_a_task_with_a_running_run_keeps_its_clean_tree(self) -> None:
        project = self.project(limit=1)
        manager = WorktreeManager(project)
        running = self.seed_task("running")
        running_path = self.make_tree(manager, running)
        self.store.save_run(
            Run(
                id="run-running",
                task_id=running.id,
                project_id="p1",
                role_id="developer",
                workflow_step="develop",
                agent_backend="claude_code",
                status="running",
            )
        )
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store,
            project,
            keep_slug=task_slug(arriving),
            in_use=self.store.task_ids_in_use("p1"),
        )

        self.assertEqual(outcome.reclaimed, ())
        self.assertEqual([e.slug for e in outcome.retained_in_use], ["running"])
        self.assertTrue(outcome.over_limit)
        self.assertTrue(running_path.is_dir())

    def test_in_use_trees_are_spared_and_an_idle_one_reclaimed(self) -> None:
        project = self.project(limit=2)
        manager = WorktreeManager(project)
        leased = self.seed_task("leased")
        idle = self.seed_task("idle")
        leased_path = self.make_tree(manager, leased)
        idle_path = self.make_tree(manager, idle)
        # The leased tree is the oldest: without the lease it would go first.
        _age(manager, leased_path, seconds=600)
        _age(manager, idle_path, seconds=60)
        self.lease(leased)
        arriving = self.seed_task("arriving")

        outcome = enforce_worktree_limit(
            self.store,
            project,
            keep_slug=task_slug(arriving),
            in_use=self.store.task_ids_in_use("p1"),
        )

        self.assertEqual([e.slug for e in outcome.reclaimed], ["idle"])
        self.assertEqual(outcome.retained_in_use, ())
        self.assertFalse(outcome.over_limit)
        self.assertTrue(leased_path.is_dir())
        self.assertFalse(idle_path.exists())

    def test_tasks_in_use_are_live_leases_and_running_runs(self) -> None:
        leased = self.seed_task("leased")
        lapsed = self.seed_task("lapsed")
        released = self.seed_task("released")
        finished = self.seed_task("finished")
        self.seed_task("untouched")
        self.lease(leased)
        self.lease(lapsed, seconds=-60)
        self.lease(released)
        self.assertTrue(
            self.store.release_lease(
                project_id="p1",
                resource_type="task",
                resource_id=released.id,
                holder_id=f"engine-{released.id}",
                lease_token=f"token-{released.id}",
            )
        )
        self.store.save_run(
            Run(
                id="run-finished",
                task_id=finished.id,
                project_id="p1",
                role_id="developer",
                workflow_step="develop",
                agent_backend="claude_code",
                status="completed",
            )
        )

        self.assertEqual(self.store.task_ids_in_use("p1"), {leased.id})


def _age(manager: WorktreeManager, path: Path, *, seconds: int) -> None:
    """Backdate a worktree's last-used signal by `seconds`."""

    index = manager.admin_dir(path) / "index"
    stamp = time.time() - seconds
    os.utime(index, (stamp, stamp))


class WorktreePathColumnTests(unittest.TestCase):
    """`tasks.worktree_path` is nullable and survives a save."""

    def test_worktree_path_is_nullable_and_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ForemanStore(self.new_database()) as store:
                store.initialize()
                store.save_project(
                    Project(id="p1", name="P", repo_path=tmp, workflow_id="development")
                )
                store.save_sprint(
                    Sprint(id="s1", project_id="p1", title="S", status="active")
                )
                task = Task(id="t1", sprint_id="s1", project_id="p1", title="T")
                store.save_task(task)

                self.assertIsNone(store.get_task("t1").worktree_path)

                task.worktree_path = f"{tmp}/.foreman/worktrees/T-1"
                store.save_task(task)
                self.assertEqual(
                    store.get_task("t1").worktree_path,
                    f"{tmp}/.foreman/worktrees/T-1",
                )

                task.worktree_path = None
                store.save_task(task)
                self.assertIsNone(store.get_task("t1").worktree_path)


class _ScriptedRunner:
    """A fake agent backend that records the tree each step was given."""

    def __init__(self, behaviours) -> None:
        self._behaviours = list(behaviours)
        self.working_dirs: list[Path] = []

    def run(self, config: AgentRunConfig):
        self.working_dirs.append(Path(config.working_dir))
        behaviour = self._behaviours.pop(0)
        yield from behaviour(config)


def _developer_commits(config: AgentRunConfig):
    work_dir = Path(config.working_dir)
    (work_dir / "feature.py").write_text("def feature():\n    return 1\n", encoding="utf-8")
    (work_dir / "ready.txt").write_text("ready\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=work_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "feat: implement the feature"],
        cwd=work_dir,
        check=True,
        capture_output=True,
    )
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent(
        "agent.message",
        payload={"text": "Implemented the feature with tests.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "result"},
    )
    yield AgentEvent("agent.completed", payload={"session_id": "s"})


def _reviewer_approves(config: AgentRunConfig):
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield ran_tests()
    yield AgentEvent(
        "agent.message",
        payload={"text": reviewed("The diff is sound.\n\nAPPROVE"), "phase": "result"},
    )
    yield AgentEvent("agent.completed", payload={"session_id": "s"})


def _quota_exhausted(config: AgentRunConfig):
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield AgentEvent(
        "agent.error",
        payload={
            "error": "You've hit your session limit",
            "quota_exhausted": True,
            "retry_after": "2026-09-05T13:20:00Z",
            "session_id": "s-quota",
        },
    )


class EngineWorktreeIsolationTests(unittest.TestCase):
    """The engine drives tasks without ever touching the operator's checkout."""

    def workspace(self, *, ignore_foreman: bool = True) -> tuple[Path, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init")
        git(repo, "checkout", "-b", "main")
        git(repo, "config", "user.email", "worktree-tests@example.com")
        git(repo, "config", "user.name", "Worktree Tests")
        (repo / "README.md").write_text("# repo\n", encoding="utf-8")
        if ignore_foreman:
            (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "chore: initial commit")
        return repo, self.new_database()

    def seed(
        self,
        store: ForemanStore,
        repo: Path,
        *,
        settings: dict | None = None,
    ) -> tuple[Project, Task]:
        store.initialize()
        project = Project(
            id="p1",
            name="Worktrees",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings={
                "task_selection_mode": "directed",
                "test_command": "test -f ready.txt",
                "default_model": "m",
                "completion_guard_enabled": False,
                **(settings or {}),
            },
        )
        store.save_project(project)
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        task = Task(
            id="t1",
            sprint_id="s1",
            project_id="p1",
            title="Implement the feature",
            status="todo",
            acceptance_criteria=SEEDED_CRITERIA,
        )
        store.save_task(task)
        return project, task

    def test_a_full_task_brings_the_operator_checkout_on_main_along(self) -> None:
        repo, db_path = self.workspace()
        head_before = git(repo, "rev-parse", "HEAD").stdout.strip()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            runner = _ScriptedRunner([_developer_commits, _reviewer_approves])
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": runner}
            )

            result = orchestrator.run_project(project.id)

            self.assertEqual(
                result.stop_reason, "sprint_resolved", store.get_task(task.id).blocked_reason
            )
            self.assertEqual(store.get_task(task.id).status, "done")

        # The operator's checkout is still on `main`, and its files show the
        # merge, as a fast-forward pull would have left them (ADR-0031).
        self.assertEqual(git(repo, "branch", "--show-current").stdout.strip(), "main")
        self.assertNotEqual(git(repo, "rev-parse", "main").stdout.strip(), head_before)
        self.assertTrue((repo / "feature.py").is_file())
        self.assertEqual(git(repo, "status", "--porcelain").stdout.strip(), "")
        with ForemanStore(db_path) as store:
            updated = [
                event
                for event in store.list_events(task_id=task.id)
                if event.event_type == "engine.checkout_updated"
            ]
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0].payload["from_sha"], head_before)

    def test_an_operator_checkout_on_its_own_branch_is_not_touched(self) -> None:
        repo, db_path = self.workspace()
        git(repo, "checkout", "-b", "operator")
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            runner = _ScriptedRunner([_developer_commits, _reviewer_approves])
            ForemanOrchestrator(store, agent_runners={"claude_code": runner}).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")
            kinds = {event.event_type for event in store.list_events(task_id=task.id)}

        self.assertEqual(git(repo, "branch", "--show-current").stdout.strip(), "operator")
        self.assertFalse((repo / "feature.py").exists())
        self.assertNotIn("engine.checkout_updated", kinds)
        self.assertNotIn("engine.checkout_behind", kinds)

    def test_agent_steps_and_the_test_command_run_in_the_task_worktree(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            runner = _ScriptedRunner([_developer_commits, _reviewer_approves])
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": runner}
            )

            orchestrator.run_project(project.id)

            expected = repo / DEFAULT_WORKTREE_ROOT / task_slug(store.get_task(task.id))
            # The reviewer runs in a sandbox beside the task's tree (ADR-0041).
            self.assertEqual(
                runner.working_dirs,
                [expected, expected.with_name(f"_sandbox-{expected.name}")],
            )
            self.assertFalse(
                [e for e in WorktreeManager(project).list() if e.slug.startswith("_sandbox-")]
            )

            test_events = [
                event
                for event in store.list_events(task_id=task.id)
                if event.event_type == "engine.test_run"
            ]
            self.assertEqual(len(test_events), 1)
            self.assertEqual(test_events[0].payload["working_dir"], str(expected))
            self.assertEqual(test_events[0].payload["exit_code"], 0)

    def test_the_projection_is_mirrored_into_the_worktree_the_agent_works_in(self) -> None:
        repo, db_path = self.workspace()
        seen: list[str] = []

        with ForemanStore(db_path) as store:
            project, _ = self.seed(store, repo)

            def developer(config: AgentRunConfig):
                # Read it from inside the tree the agent was handed: the point
                # is that `.foreman/context.md` is there, not only in the
                # operator's checkout.
                context = Path(config.working_dir) / ".foreman" / "context.md"
                seen.append(context.read_text(encoding="utf-8"))
                yield from _developer_commits(config)

            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner([developer, _reviewer_approves])
                },
            )
            orchestrator.run_project(project.id)

        self.assertEqual(len(seen), 1)
        self.assertIn("# Sprint Context", seen[0])
        self.assertIn("Implement the feature", seen[0])

    def test_the_merge_lands_through_the_integration_worktree(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [_developer_commits, _reviewer_approves]
                    )
                },
            )

            orchestrator.run_project(project.id)

            merge_events = [
                event
                for event in store.list_events(task_id=task.id)
                if event.event_type == "engine.merge"
            ]
            self.assertEqual(len(merge_events), 1)
            integration = repo / DEFAULT_WORKTREE_ROOT / INTEGRATION_WORKTREE_NAME
            self.assertEqual(merge_events[0].payload["worktree"], str(integration))
            self.assertTrue(integration.is_dir())
            self.assertEqual(
                git(integration, "branch", "--show-current").stdout.strip(), "main"
            )
            # The merge itself happens in the integration tree.
            self.assertTrue((integration / "feature.py").is_file())

    def test_a_hand_commit_on_main_does_not_block_the_next_merge(self) -> None:
        # FOR-F7: the integration tree exists from an earlier merge; a person
        # then commits to main from their own checkout.
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            integration = WorktreeManager(project).ensure_integration()
            (repo / "README.md").write_text("# edited by hand\n", encoding="utf-8")
            git(repo, "commit", "-am", "docs: a hand commit on main")
            self.assertFalse(is_worktree_clean(integration))
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [_developer_commits, _reviewer_approves]
                    )
                },
            )

            orchestrator.run_project(project.id)

            blocked = [
                event.payload
                for event in store.list_events(task_id=task.id)
                if event.event_type == "engine.merge_blocked"
            ]
            self.assertEqual(blocked, [])
            self.assertEqual(store.get_task(task.id).status, "done")
            self.assertTrue(is_worktree_clean(integration))
            self.assertEqual(
                (integration / "README.md").read_text(encoding="utf-8"), "# edited by hand\n"
            )
            self.assertTrue((integration / "feature.py").is_file())

    def test_the_merge_is_backed_by_tests_and_review_of_the_head_commit(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [_developer_commits, _reviewer_approves]
                    )
                },
            )

            orchestrator.run_project(project.id)

            finished = store.get_task(task.id)
            self.assertEqual(finished.status, "done")
            evidence = finished.completion_evidence
            self.assertIsNotNone(evidence)
            self.assertEqual(evidence.proof_status, "passed")
            self.assertEqual(evidence.tests_status, "passed")
            self.assertTrue(evidence.head_sha)
            self.assertEqual(evidence.tested_sha, evidence.head_sha)
            self.assertEqual(evidence.review_outcome, "approve")
            self.assertEqual(evidence.reviewed_sha, evidence.head_sha)
            recorded = [
                event
                for event in store.list_events(task_id=task.id)
                if event.event_type == "engine.review_recorded"
            ]
            self.assertEqual(len(recorded), 1)
            self.assertEqual(recorded[0].payload["head_sha"], evidence.head_sha)

    def test_guidance_reaches_the_developer_once_and_the_reviewer_sees_it_as_context(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            note_run = Run(
                id="run-note",
                task_id=task.id,
                project_id=project.id,
                role_id="human",
                workflow_step="message",
                agent_backend="human",
                status="completed",
                outcome="message",
            )
            store.save_run(note_run)
            store.save_event(
                Event(
                    id="evt-note-1",
                    run_id=note_run.id,
                    task_id=task.id,
                    project_id=project.id,
                    event_type="human.message",
                    timestamp="2026-01-01T00:00:00+00:00",
                    role_id="human",
                    payload={"text": "Name the function feature_flag."},
                )
            )
            prompts: list[str] = []

            def recording(behaviour):
                def run(config: AgentRunConfig):
                    prompts.append(config.prompt)
                    yield from behaviour(config)

                return run

            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [recording(_developer_commits), recording(_reviewer_approves)]
                    )
                },
            )

            orchestrator.run_project(project.id)

            self.assertEqual(len(prompts), 2)
            self.assertIn("## Guidance from a user", prompts[0])
            self.assertIn("Name the function feature_flag.", prompts[0])
            # Delivered once, to the developer. The reviewer is shown it as
            # what the developer was told, not as guidance for itself.
            self.assertNotIn("## Guidance from a user", prompts[1])
            self.assertIn("## What a user told the developer", prompts[1])
            self.assertIn("given to the developer) Name the function feature_flag.", prompts[1])
            delivered = [
                event
                for event in store.list_events(task_id=task.id)
                if event.event_type == "human.message_delivered"
            ]
            self.assertEqual(len(delivered), 1)
            self.assertEqual(delivered[0].payload["message_event_ids"], ["evt-note-1"])
            self.assertEqual(delivered[0].payload["role"], "developer")
            self.assertEqual(delivered[0].payload["step"], "develop")

    def test_mark_done_removes_the_worktree_and_forgets_the_path(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [_developer_commits, _reviewer_approves]
                    )
                },
            )

            orchestrator.run_project(project.id)

            finished = store.get_task(task.id)
            self.assertEqual(finished.status, "done")
            self.assertIsNone(finished.worktree_path)
            removals = [
                event
                for event in store.list_events(task_id=task.id)
                if event.event_type == "engine.worktree_removed"
            ]
            self.assertEqual(len(removals), 1)
            self.assertFalse(Path(removals[0].payload["path"]).exists())

    def test_a_human_gate_pause_keeps_the_worktree(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo, settings={"merge_approval": "human"})
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [_developer_commits, _reviewer_approves]
                    )
                },
            )

            orchestrator.run_project(project.id)

            paused = store.get_task(task.id)
            self.assertEqual(paused.workflow_current_step, "merge_approval")
            self.assertIsNotNone(paused.worktree_path)
            worktree = Path(paused.worktree_path)
            self.assertTrue(worktree.is_dir())
            self.assertTrue((worktree / "feature.py").is_file())

    def test_a_quota_pause_keeps_the_worktree(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([_quota_exhausted])}
            )

            result = orchestrator.run_project(project.id)

            self.assertEqual(result.stop_reason, "quota_exhausted")
            paused = store.get_task(task.id)
            self.assertEqual(paused.status, "in_progress")
            self.assertIsNotNone(paused.worktree_path)
            self.assertTrue(Path(paused.worktree_path).is_dir())

    def test_an_in_progress_task_without_a_worktree_gets_one_on_its_next_visit(self) -> None:
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            # A task from before this feature: branch already created by an
            # older engine, no worktree recorded.
            git(repo, "branch", "feat/t1-implement-the-feature")
            task.status = "in_progress"
            task.branch_name = "feat/t1-implement-the-feature"
            move_task(task, "develop", made_by="step", outcome="test", again=True)
            task.worktree_path = None
            store.save_task(task)

            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [_developer_commits, _reviewer_approves]
                    )
                },
            )
            result = orchestrator.run_project(project.id)

            self.assertEqual(
                result.stop_reason, "sprint_resolved", store.get_task(task.id).blocked_reason
            )
            self.assertEqual(store.get_task(task.id).status, "done")

    def test_uncommitted_work_in_the_operator_checkout_never_blocks_a_task(self) -> None:
        """The engine judges the task's tree, not the operator's."""
        repo, db_path = self.workspace()
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            # A person is mid-edit in their own checkout while the task runs.
            (repo / "operator-scratch.txt").write_text("half a thought\n", encoding="utf-8")

            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [_developer_commits, _reviewer_approves]
                    )
                },
            )
            result = orchestrator.run_project(project.id)

            self.assertEqual(
                result.stop_reason, "sprint_resolved", store.get_task(task.id).blocked_reason
            )
            self.assertEqual(store.get_task(task.id).status, "done")

        # Their edit is still there, untracked and untouched.
        self.assertEqual(
            (repo / "operator-scratch.txt").read_text(encoding="utf-8"),
            "half a thought\n",
        )

    def test_a_run_fails_at_the_start_when_the_worktree_root_is_not_ignored(self) -> None:
        repo, db_path = self.workspace(ignore_foreman=False)
        with ForemanStore(db_path) as store:
            project, task = self.seed(store, repo)
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([])}
            )

            with self.assertRaises(OrchestratorError) as caught:
                orchestrator.run_project(project.id)

            self.assertIn("does not ignore", str(caught.exception))
            # Nothing was started: the task is untouched.
            self.assertEqual(store.get_task(task.id).status, "todo")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
