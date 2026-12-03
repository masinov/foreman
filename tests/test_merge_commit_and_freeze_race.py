"""Tests for exact merge-commit judging/description, post-merge moved branch
checks, BEGIN IMMEDIATE frozen saves, and bounded nested-repo hashing (FOR-102, FOR-154).
"""

from __future__ import annotations

import pytest
import sqlite3
import time
from pathlib import Path
from unittest import mock

from foreman.domain.frozen import Frozen, FrozenPin
from foreman.domain.models import CompletionEvidence, Project, Sprint, Task
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.builtins import merge as merge_builtin
from foreman.repo import git as git_repo
from foreman.repo.git import head_sha
from foreman.repo.worktrees import WorktreeManager
from foreman.store import ForemanStore

from engine_support import RepoTestCase


def _lock_errors() -> tuple[type[Exception], ...]:
    # A writer that cannot get the lock in time: SQLite's error, or Postgres's lock timeout.
    try:
        import psycopg.errors
    except ImportError:
        return (sqlite3.OperationalError,)
    return (sqlite3.OperationalError, psycopg.errors.LockNotAvailable)


_LOCK_ERRORS = _lock_errors()


class MergeCommitAndFreezeRaceTests(RepoTestCase):
    def _init_project_repo(self) -> tuple[Path, Path, ForemanStore, Project, Sprint]:
        repo_path, db_path = self.create_workspace()
        self.git(repo_path, "init")
        self.git(repo_path, "checkout", "-b", "main")
        self.git(repo_path, "config", "user.email", "foreman-tests@example.com")
        self.git(repo_path, "config", "user.name", "Foreman Tests")
        self.write_text(repo_path / ".gitignore", ".foreman/\n")
        self.write_text(repo_path / "README.md", "# Repo\n")
        self.commit_all(repo_path, "chore: initial")

        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project = Project(
            id="proj-merge",
            name="Merge Project",
            repo_path=str(repo_path),
            workflow_id="development",
            settings={"generate_changelog": True, "adr_dir": "docs/adr"},
        )
        sprint = Sprint(
            id="sprint-merge",
            project_id=project.id,
            title="Merge Sprint",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        return repo_path, db_path, store, project, sprint

    @staticmethod
    def _passing_evidence(task: Task, head: str, changed: tuple[str, ...]) -> CompletionEvidence:
        return CompletionEvidence(
            task_id=task.id,
            task_title=task.title,
            acceptance_criteria=task.acceptance_criteria or "Criteria met",
            changed_files=changed,
            head_sha=head,
            tests_status="passed",
            proof_status="passed",
            review_outcome="approve",
            reviewed_sha=head,
        )

    def test_update_task_engine_state_holds_write_lock_across_frozen_read_and_write(
        self,
    ) -> None:
        """A person's frozen acceptance cannot commit between the engine's read and write (FOR-154)."""

        _repo_path, db_path, store, project, sprint = self._init_project_repo()
        initial_frozen = Frozen(
            ("plan.md",),
            "c1",
            "plan",
            pins={"plan.md": FrozenPin("blob1", "base1", "100644")},
        )
        task = Task(
            id="task-race",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Race test",
            status="in_progress",
            frozen=initial_frozen,
        )
        store.save_task(task)

        # Read task as the engine does (sets frozen_read).
        engine_task = store.get_task(task.id)
        assert engine_task is not None
        engine_task.frozen = Frozen(
            ("plan.md", "spec.md"),
            "c2",
            "plan",
            pins={
                "plan.md": FrozenPin("blob1", "base1", "100644"),
                "spec.md": FrozenPin("blob2", "base1", "100644"),
            },
        )

        # A second connection (short timeout, zero retries) simulates a concurrent
        # person accepting a frozen change while the engine is between its read and update.
        person_store = ForemanStore(db_path, busy_timeout_seconds=0.05, write_retries=0)
        self.addCleanup(person_store.close)
        accepted = Frozen(
            ("plan.md",),
            "c1",
            "plan",
            pins={"plan.md": FrozenPin("blob_accepted", "base1", "100644")},
        )
        expected_text = person_store.frozen_record(task.id)

        lock_blocked_concurrent_writer = False
        real_merged = Frozen.merged

        def merged_with_concurrent_probe(
            self_frozen: Frozen, *, base: Frozen, theirs: Frozen
        ) -> Frozen:
            nonlocal lock_blocked_concurrent_writer
            try:
                person_store.replace_frozen(task.id, expected=expected_text, frozen=accepted)
            except _LOCK_ERRORS:
                lock_blocked_concurrent_writer = True
            return real_merged(self_frozen, base=base, theirs=theirs)

        with mock.patch.object(Frozen, "merged", merged_with_concurrent_probe):
            self.assertTrue(store.update_task_engine_state(engine_task))

        self.assertTrue(
            lock_blocked_concurrent_writer,
            "BEGIN IMMEDIATE must block concurrent writers between SELECT and UPDATE",
        )

        # Also verify two real threads serialize cleanly: person accepts first,
        # engine waits and merges both changes instead of overwriting acceptance.
        person_store_blocking = ForemanStore(db_path, busy_timeout_seconds=5.0, write_retries=3)
        self.addCleanup(person_store_blocking.close)
        current_task = store.get_task(task.id)
        assert current_task is not None
        expected2 = person_store_blocking.frozen_record(task.id)
        person_accepted = Frozen(
            ("plan.md", "spec.md"),
            "c2",
            "plan",
            pins={
                "plan.md": FrozenPin("blob_accepted_2", "base1", "100644"),
                "spec.md": FrozenPin("blob2", "base1", "100644"),
            },
        )
        self.assertTrue(
            person_store_blocking.replace_frozen(
                task.id, expected=expected2, frozen=person_accepted
            )
        )
        current_task.frozen = Frozen(
            ("plan.md", "spec.md", "extra.md"),
            "c3",
            "plan",
            pins={
                "plan.md": FrozenPin("blob1", "base1", "100644"),
                "spec.md": FrozenPin("blob2", "base1", "100644"),
                "extra.md": FrozenPin("blob3", "base1", "100644"),
            },
        )
        self.assertTrue(store.update_task_engine_state(current_task))
        final_task = store.get_task(task.id)
        assert final_task is not None
        self.assertEqual(final_task.frozen.pins["plan.md"].blob, "blob_accepted_2")
        self.assertIn("extra.md", final_task.frozen.pins)

    def test_merge_message_and_adr_check_describe_the_commit_merged_not_live_branch(
        self,
    ) -> None:
        """Merge message change file & ADR check read merge_commit, and post-merge move emits engine.merge_retest (FOR-102, FOR-154)."""

        repo_path, _db_path, store, project, sprint = self._init_project_repo()
        task = Task(
            id="task-msg",
            task_key="FOR-900",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Add feature cleanly",
            task_type="feature",
            status="in_progress",
            acceptance_criteria="Criteria met",
            workflow_current_step="merge",
            branch_name="feat/for-900",
        )
        worktree = WorktreeManager(project).ensure(task)
        self.write_text(worktree / "src" / "app.py", "def run():\n    return 1\n")
        self.write_text(
            worktree / "changes" / "FOR-900.md",
            "# Approved title\n\n- Approved bullet.\n",
        )
        self.commit_all(worktree, "feat: approved commit")
        judged = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert judged is not None

        # A later commit lands on the branch with a DIFFERENT change note and an ADR.
        self.write_text(
            worktree / "changes" / "FOR-900.md",
            "# Later unapproved title\n\n- Later bullet.\n",
        )
        self.write_text(
            worktree / "docs" / "adr" / "new-later-decision.md",
            "# ADR-XXXX: Later unapproved decision\n\n- Status: Proposed\n",
        )
        self.commit_all(worktree, "feat: later unapproved commit")
        later_head = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert later_head is not None and later_head != judged

        task.worktree_path = str(worktree)
        store.save_task(task)
        saved = store.get_task(task.id)
        assert saved is not None

        # Execute _builtin:merge approving only `judged`.
        result = BuiltinExecutor().execute(
            "_builtin:merge",
            project=project,
            task=saved,
            step_id="merge",
            carried_output=None,
            store=store,
            merge_commit=judged,
            evidence_builder=lambda t, _p: self._passing_evidence(
                t, judged, ("src/app.py", "changes/FOR-900.md")
            ),
        )

        # Merge message came from `judged`, not the later branch head; later ADR was NOT numbered.
        commit_msg = self.git(repo_path, "log", "-1", "--pretty=%B", "main").stdout
        self.assertIn("Approved bullet", commit_msg)
        self.assertNotIn("Later bullet", commit_msg)
        main_tree = self.git(repo_path, "ls-tree", "-r", "--name-only", "main").stdout
        self.assertNotIn("later-decision", main_tree)
        # Because the branch tip moved past `judged`, the task goes back to test (not done).
        self.assertEqual(result.outcome, "updated")
        retest_events = [e for e in result.events if e.event_type == "engine.merge_retest"]
        self.assertEqual(len(retest_events), 1)
        self.assertEqual(retest_events[0].payload["reason"], "branch_moved_during_merge")
        self.assertEqual(retest_events[0].payload["landed_sha"], judged)
        self.assertEqual(retest_events[0].payload["head_sha"], later_head)

    def test_commit_made_at_each_point_of_merge_step_is_never_left_behind(self) -> None:
        """A commit made before evidence, during evidence, or during merge routes to retest and is never left silently (FOR-154)."""

        repo_path, _db_path, store, project, sprint = self._init_project_repo()
        task = Task(
            id="task-windows",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Window checks",
            task_type="feature",
            status="in_progress",
            acceptance_criteria="Criteria met",
            workflow_current_step="merge",
            branch_name="feat/windows",
        )
        worktree = WorktreeManager(project).ensure(task)
        self.write_text(worktree / "src" / "a.py", "a = 1\n")
        self.commit_all(worktree, "feat: initial")
        first = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert first is not None
        task.worktree_path = str(worktree)
        store.save_task(task)
        saved = store.get_task(task.id)
        assert saved is not None

        # Window 1: branch moved between reading `judged` and building evidence (`only_stale` / `moved`).
        def evidence_with_concurrent_commit(t: Task, _p: Project) -> CompletionEvidence:
            self.write_text(worktree / "src" / "b.py", "b = 2\n")
            self.commit_all(worktree, "feat: committed during guard")
            now_head = head_sha(str(repo_path), f"refs/heads/{t.branch_name}")
            assert now_head is not None
            return self._passing_evidence(t, now_head, ("src/a.py", "src/b.py"))

        res1 = BuiltinExecutor().execute(
            "_builtin:merge",
            project=project,
            task=saved,
            step_id="merge",
            carried_output=None,
            store=store,
            evidence_builder=evidence_with_concurrent_commit,
        )
        self.assertEqual(res1.outcome, "updated")
        # Nothing merged while moving during guard.
        self.assertEqual(
            head_sha(str(repo_path), "refs/heads/main"),
            self.git(repo_path, "rev-list", "--max-parents=0", "main").stdout.strip(),
        )

        # Window 2: commit lands during `merge_branch` itself (fails without the post-merge moved check!).
        second = head_sha(str(repo_path), f"refs/heads/{task.branch_name}")
        assert second is not None
        real_merge_branch = merge_builtin.merge_branch

        def merge_branch_while_branch_moves(*args, **kwargs):
            merged_res = real_merge_branch(*args, **kwargs)
            self.write_text(worktree / "src" / "c.py", "c = 3\n")
            self.commit_all(worktree, "feat: committed during git merge")
            return merged_res

        with mock.patch.object(merge_builtin, "merge_branch", side_effect=merge_branch_while_branch_moves):
            res2 = BuiltinExecutor().execute(
                "_builtin:merge",
                project=project,
                task=saved,
                step_id="merge",
                carried_output=None,
                store=store,
                evidence_builder=lambda t, _p: self._passing_evidence(
                    t, second, ("src/a.py", "src/b.py")
                ),
            )
        self.assertEqual(res2.outcome, "updated")
        self.assertEqual([e.event_type for e in res2.events if e.event_type == "engine.merge_retest"], ["engine.merge_retest"])
        # No false merge_blocked event!
        self.assertEqual([e for e in res2.events if e.event_type == "engine.merge_blocked"], [])

    def test_nested_state_bounds_hashing_on_large_untracked_tree(self) -> None:
        """A large untracked tree inside a nested repository bounds full hashing and still detects edits (FOR-154)."""

        repo_path, _db_path, _store, _project, _sprint = self._init_project_repo()
        nested = repo_path / "subrepo"
        nested.mkdir()
        self.git(nested, "init")
        self.git(nested, "config", "user.email", "foreman-tests@example.com")
        self.git(nested, "config", "user.name", "Foreman Tests")
        self.write_text(nested / "tracked.txt", "ok\n")
        self.commit_all(nested, "chore: nested init")

        for idx in range(15):
            self.write_text(nested / f"untracked_{idx:02d}.txt", f"payload-{idx}\n")

        with (
            mock.patch.object(git_repo, "_NESTED_MAX_HASHED_FILES", 5),
            mock.patch.object(git_repo, "_hash_file", wraps=git_repo._hash_file) as hashed,
        ):
            snap1 = git_repo._nested_state(nested)
            self.assertEqual(hashed.call_count, 5)

            # Modifying even an untracked file beyond the cap changes size/mtime -> different digest.
            time.sleep(0.01)
            self.write_text(nested / "untracked_14.txt", "payload-14-changed!\n")
            snap2 = git_repo._nested_state(nested)
            self.assertNotEqual(snap1, snap2)
