"""The git helpers the engine relies on, against real repositories."""

from __future__ import annotations

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from foreman.repo.git import (
    GitError,
    branch_exists,
    commits_behind,
    current_branch,
    follow_branch_in_checkout,
    head_sha,
    is_worktree_clean,
    merge_branch,
    merge_in_progress,
    merge_preflight,
    run_git,
    sync_branch_with_base,
    task_commits_on_default_branch,
    worktree_branch,
)


class GitHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.repo = Path(self._temp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("checkout", "-q", "-b", "main")
        self.git("config", "user.email", "git-tests@example.com")
        self.git("config", "user.name", "Git Tests")
        self.commit("README.md", "# repo\n", "chore: initial commit")

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def commit(self, name: str, content: str, message: str) -> str:
        (self.repo / name).write_text(content, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def branch(self, name: str, *, from_ref: str = "main") -> None:
        self.git("checkout", "-q", "-b", name, from_ref)

    # ── reading state ────────────────────────────────────────────────────

    def test_head_sha_branch_exists_and_current_branch(self) -> None:
        sha = self.git("rev-parse", "HEAD")

        self.assertEqual(head_sha(self.repo), sha)
        self.assertEqual(head_sha(self.repo, "refs/heads/main"), sha)
        self.assertIsNone(head_sha(self.repo, "refs/heads/nope"))
        self.assertTrue(branch_exists(self.repo, "main"))
        self.assertFalse(branch_exists(self.repo, "nope"))
        self.assertEqual(current_branch(self.repo), "main")
        self.assertEqual(worktree_branch(self.repo), "main")

    def test_a_detached_head_has_no_worktree_branch(self) -> None:
        self.git("checkout", "-q", "--detach")

        self.assertIsNone(worktree_branch(self.repo))

    def test_is_worktree_clean_sees_modified_staged_and_untracked_files(self) -> None:
        self.assertTrue(is_worktree_clean(self.repo))
        (self.repo / "new.txt").write_text("x", encoding="utf-8")
        self.assertFalse(is_worktree_clean(self.repo))
        self.git("add", "new.txt")
        self.assertFalse(is_worktree_clean(self.repo))
        self.git("commit", "-q", "-m", "feat: new")
        self.assertTrue(is_worktree_clean(self.repo))
        (self.repo / "README.md").write_text("changed", encoding="utf-8")
        self.assertFalse(is_worktree_clean(self.repo))

    def test_run_git_raises_on_failure_unless_told_not_to(self) -> None:
        with self.assertRaises(GitError):
            run_git(self.repo, "rev-parse", "no-such-ref")
        result = run_git(self.repo, "rev-parse", "no-such-ref", check=False)
        self.assertNotEqual(result.returncode, 0)

    def test_commits_behind_counts_what_the_branch_lacks(self) -> None:
        self.branch("feat/a")
        self.git("checkout", "-q", "main")
        self.commit("one.txt", "1", "feat: one")
        self.commit("two.txt", "2", "feat: two")

        self.assertEqual(commits_behind(self.repo, "feat/a", "main"), 2)
        self.assertEqual(commits_behind(self.repo, "main", "feat/a"), 0)
        self.assertEqual(commits_behind(self.repo, "nope", "main"), 0)

    # ── merging ──────────────────────────────────────────────────────────

    def test_merge_branch_merges_and_leaves_the_target_checked_out(self) -> None:
        self.branch("feat/a")
        self.commit("feature.py", "x = 1\n", "feat: a")

        result = merge_branch(self.repo, "feat/a", "main")

        self.assertTrue(result.success, result.detail)
        self.assertFalse(result.conflict)
        self.assertEqual(result.sha, self.git("rev-parse", "HEAD").strip())
        self.assertEqual(current_branch(self.repo), "main")
        self.assertTrue((self.repo / "feature.py").is_file())
        self.assertIn("Merge branch 'feat/a'", self.git("log", "-1", "--format=%s"))

    def test_a_conflicting_merge_is_reported_and_leaves_no_merge_in_progress(self) -> None:
        self.branch("feat/a")
        self.commit("README.md", "# theirs\n", "feat: theirs")
        self.git("checkout", "-q", "main")
        ours = self.commit("README.md", "# ours\n", "feat: ours")

        result = merge_branch(self.repo, "feat/a", "main")

        self.assertFalse(result.success)
        self.assertTrue(result.conflict)
        self.assertFalse(merge_in_progress(self.repo))
        self.assertTrue(is_worktree_clean(self.repo))
        self.assertEqual(head_sha(self.repo), ours)

    def test_merge_in_progress_is_true_only_while_a_merge_is_unconcluded(self) -> None:
        self.branch("feat/a")
        self.commit("README.md", "# theirs\n", "feat: theirs")
        self.git("checkout", "-q", "main")
        self.commit("README.md", "# ours\n", "feat: ours")
        self.assertFalse(merge_in_progress(self.repo))

        subprocess.run(["git", "merge", "feat/a"], cwd=self.repo, capture_output=True)

        self.assertTrue(merge_in_progress(self.repo))
        self.git("merge", "--abort")
        self.assertFalse(merge_in_progress(self.repo))

    def test_sync_branch_with_base_brings_the_base_into_the_branch(self) -> None:
        self.branch("feat/a")
        self.commit("feature.py", "x = 1\n", "feat: a")
        self.git("checkout", "-q", "main")
        self.commit("base.py", "y = 2\n", "feat: base moved")

        result = sync_branch_with_base(self.repo, "feat/a", "main")

        self.assertTrue(result.success, result.detail)
        self.assertEqual(current_branch(self.repo), "feat/a")
        self.assertTrue((self.repo / "base.py").is_file())
        self.assertEqual(commits_behind(self.repo, "feat/a", "main"), 0)

    def test_a_conflicting_sync_is_aborted_and_reported(self) -> None:
        self.branch("feat/a")
        head = self.commit("README.md", "# theirs\n", "feat: theirs")
        self.git("checkout", "-q", "main")
        self.commit("README.md", "# ours\n", "feat: ours")

        result = sync_branch_with_base(self.repo, "feat/a", "main")

        self.assertFalse(result.success)
        self.assertTrue(result.conflict)
        self.assertFalse(merge_in_progress(self.repo))
        self.assertEqual(head_sha(self.repo, "refs/heads/feat/a"), head)

    # ── preflight ────────────────────────────────────────────────────────

    def test_merge_preflight_names_what_is_wrong(self) -> None:
        self.branch("feat/a")
        self.commit("feature.py", "x = 1\n", "feat: a")
        self.git("checkout", "-q", "main")

        def reason(**kwargs: str) -> str | None:
            result = merge_preflight(self.repo, **kwargs)
            return None if result.success else result.reason

        self.assertIsNone(reason(source_branch="feat/a", target_branch="main"))
        self.assertEqual(reason(source_branch="nope", target_branch="main"), "missing_source")
        self.assertEqual(reason(source_branch="feat/a", target_branch="nope"), "missing_target")
        self.assertEqual(reason(source_branch="main", target_branch="main"), "same_branch")
        (self.repo / "README.md").write_text("dirty", encoding="utf-8")
        self.assertEqual(reason(source_branch="feat/a", target_branch="main"), "dirty_worktree")

    # ── what may be on the default branch ────────────────────────────────

    def test_a_tasks_own_commit_on_the_default_branch_is_found(self) -> None:
        seen = head_sha(self.repo, "refs/heads/main")
        self.branch("feat/a")
        leaked = self.commit("feature.py", "x = 1\n", "feat: a")
        self.git("checkout", "-q", "main")

        self.assertEqual(
            task_commits_on_default_branch(
                self.repo, task_branch="feat/a", default_branch="main", default_shas_seen=(seen,)
            ),
            (),
        )
        self.git("merge", "-q", "--ff-only", "feat/a")
        self.assertEqual(
            task_commits_on_default_branch(
                self.repo, task_branch="feat/a", default_branch="main", default_shas_seen=(seen,)
            ),
            (leaked,),
        )

    def test_the_default_branch_moving_on_its_own_is_not_the_tasks_doing(self) -> None:
        seen = head_sha(self.repo, "refs/heads/main")
        self.branch("feat/a")
        self.commit("feature.py", "x = 1\n", "feat: a")
        self.git("checkout", "-q", "main")
        self.commit("other.py", "y = 2\n", "feat: someone else's work")

        self.assertEqual(
            task_commits_on_default_branch(
                self.repo, task_branch="feat/a", default_branch="main", default_shas_seen=(seen,)
            ),
            (),
        )


    def _leaked(self, seen: str) -> tuple[str, ...]:
        return task_commits_on_default_branch(
            self.repo, task_branch="feat/a", default_branch="main", default_shas_seen=(seen,)
        )

    def test_the_default_branchs_new_commits_merged_into_the_task_are_not_its_own(self) -> None:
        seen = head_sha(self.repo, "refs/heads/main")
        self.branch("feat/a")
        self.commit("feature.py", "x = 1\n", "feat: a")
        self.git("checkout", "-q", "main")
        self.commit("other.py", "y = 2\n", "feat: someone else's work")
        self.git("checkout", "-q", "feat/a")
        self.git("merge", "-q", "--no-edit", "main")

        self.assertEqual(self._leaked(seen), ())

    def test_a_fast_forward_reset_or_rebase_onto_the_default_branch_is_not_a_leak(self) -> None:
        seen = head_sha(self.repo, "refs/heads/main")
        self.branch("feat/a")
        self.git("checkout", "-q", "main")
        first = self.commit("one.py", "1\n", "feat: someone else's work")
        self.git("checkout", "-q", "feat/a")
        self.git("merge", "-q", "--ff-only", "main")
        self.assertEqual(self._leaked(seen), ())

        self.git("checkout", "-q", "main")
        self.commit("two.py", "2\n", "feat: more of it")
        self.git("checkout", "-q", "feat/a")
        self.git("reset", "-q", "--hard", "main")
        self.assertEqual(self._leaked(seen), ())

        self.git("checkout", "-q", "main")
        self.commit("three.py", "3\n", "feat: and more")
        self.git("checkout", "-q", "feat/a")
        self.git("rebase", "-q", "main")
        self.assertEqual(self._leaked(seen), ())
        self.git("merge-base", "--is-ancestor", first, "feat/a")

    def test_the_tasks_commit_on_a_default_branch_that_also_moved_is_found(self) -> None:
        seen = head_sha(self.repo, "refs/heads/main")
        self.branch("feat/a")
        own = self.commit("feature.py", "x = 1\n", "feat: a")
        self.git("checkout", "-q", "main")
        other = self.commit("other.py", "y = 2\n", "feat: someone else's work")
        self.git("checkout", "-q", "feat/a")
        self.git("merge", "-q", "--no-edit", "main")
        merge = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "feat/a")

        leaked = self._leaked(seen)
        self.assertEqual(set(leaked), {own, merge})
        self.assertNotIn(other, leaked)

    def test_without_a_reflog_every_shared_commit_counts_as_the_tasks(self) -> None:
        seen = head_sha(self.repo, "refs/heads/main")
        self.branch("feat/a")
        self.git("checkout", "-q", "main")
        other = self.commit("other.py", "y = 2\n", "feat: someone else's work")
        self.git("checkout", "-q", "feat/a")
        self.git("merge", "-q", "--ff-only", "main")
        self.git("reflog", "expire", "--expire=all", "--all")
        shutil.rmtree(self.repo / ".git" / "logs" / "refs" / "heads", ignore_errors=True)

        self.assertEqual(self._leaked(seen), (other,))


class LeakEvidenceTests(unittest.TestCase):
    """FOR-133: a commit on both branches is the default branch's own only with
    evidence that the default branch had it first (the first five tests are the
    review's reproductions of FOR-118's misses)."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.repo = Path(self._temp.name) / "repo"
        self.repo.mkdir()
        self.clock: int | None = None
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "T")
        self.commit("README", "r\n", "chore: first")
        self.seen = head_sha(self.repo, "refs/heads/main")
        self.git("checkout", "-q", "-b", "feat/a")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        env = dict(os.environ)
        if self.clock is not None:
            # The reflog's time is the committer's: this fixes both.
            env["GIT_COMMITTER_DATE"] = f"@{self.clock} +0000"
            env["GIT_AUTHOR_DATE"] = f"@{self.clock} +0000"
        return subprocess.run(
            ["git", *args], cwd=cwd or self.repo, check=True, capture_output=True, text=True,
            env=env,
        ).stdout.strip()

    def at(self, moment: int) -> None:
        self.clock = 1_900_000_000 + moment

    def commit(self, name: str, text: str, message: str, cwd: Path | None = None) -> str:
        where = cwd or self.repo
        (where / name).write_text(text)
        self.git("add", name, cwd=where)
        self.git("commit", "-q", "-m", message, cwd=where)
        return self.git("rev-parse", "HEAD", cwd=where)

    def main_tree(self) -> Path:
        """main checked out in a worktree of its own, as an operator's checkout."""

        tree = Path(self._temp.name) / "main-tree"
        self.git("worktree", "add", "-q", str(tree), "main")
        return tree

    def leaked(self, branch: str = "feat/a") -> tuple[str, ...]:
        return task_commits_on_default_branch(
            str(self.repo), task_branch=branch, default_branch="main",
            default_shas_seen=(self.seen,),
        )

    # ── the review's reproductions ───────────────────────────────────────

    def test_control_an_ordinary_leak_is_found(self) -> None:
        own = self.commit("a.py", "1\n", "feat: a")
        self.git("update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked(), (own,))

    def test_n1_a_commit_message_that_says_fast_forward_hides_a_leak(self) -> None:
        own = self.commit("a.py", "1\n", "fix: fast-forward the queue")
        self.git("update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked(), (own,))

    def test_n2_a_leak_made_on_another_branch_then_reset_onto(self) -> None:
        self.git("checkout", "-q", "-b", "scratch")
        own = self.commit("a.py", "1\n", "feat: a")
        self.git("checkout", "-q", "feat/a")
        self.git("reset", "-q", "--hard", "scratch")
        self.git("update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked(), (own,))

    def test_n3_a_leak_made_on_another_branch_then_fast_forwarded_to(self) -> None:
        self.git("checkout", "-q", "-b", "scratch")
        own = self.commit("a.py", "1\n", "feat: a")
        self.git("checkout", "-q", "feat/a")
        self.git("merge", "-q", "--ff-only", "scratch")
        self.git("update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked(), (own,))

    def test_n4_the_task_branch_deleted_and_made_again(self) -> None:
        own = self.commit("a.py", "1\n", "feat: a")
        self.git("checkout", "-q", "--detach")
        self.git("branch", "-q", "-D", "feat/a")
        self.git("checkout", "-q", "-b", "feat/a")
        self.git("update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked(), (own,))

    # ── words in a reflog entry decide nothing ───────────────────────────

    def test_commit_messages_that_read_like_operations_hide_no_leak(self) -> None:
        for message in (
            "fix: fast-forward the queue",
            "reset: the cache",
            "rebase finished: refs/heads/feat/a onto main",
            "merge main: Fast-forward",
            "branch: Created from main",
        ):
            with self.subTest(message):
                own = self.commit("a.py", message + "\n", message)
                self.git("update-ref", "refs/heads/main", own)
                self.assertIn(own, self.leaked())
                self.seen = own

    def test_branch_names_that_read_like_operations_hide_no_leak(self) -> None:
        for name in ("fast-forward", "reset", "rebase", "Fast-forward"):
            with self.subTest(name):
                self.git("checkout", "-q", "-b", name)
                own = self.commit("a.py", name + "\n", "feat: a")
                self.git("checkout", "-q", "feat/a")
                self.git("merge", "-q", "--no-edit", name)
                self.git("update-ref", "refs/heads/main", own)
                self.assertEqual(self.leaked(), (own,))
                self.seen = own

    def test_a_task_branch_whose_name_reads_like_an_operation_is_judged_the_same(self) -> None:
        self.git("checkout", "-q", "-b", "fix/fast-forward-reset-rebase")
        own = self.commit("a.py", "1\n", "feat: a")
        self.git("update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked("fix/fast-forward-reset-rebase"), (own,))

    # ── several commits at a time ────────────────────────────────────────

    def test_the_tasks_commits_rebased_several_at_once_then_leaked(self) -> None:
        self.commit("a.py", "1\n", "feat: a")
        self.commit("b.py", "2\n", "feat: b")
        other = self.commit("other.py", "3\n", "chore: main moves", cwd=self.main_tree())
        self.git("rebase", "-q", "main")
        rebased = self.git("rev-list", "feat/a", "^main").split()
        self.assertEqual(len(rebased), 2)
        self.git("update-ref", "refs/heads/main", "feat/a")

        leaked = self.leaked()
        self.assertEqual(set(leaked), set(rebased))
        self.assertNotIn(other, leaked)

    def _upstream_of_three(self) -> tuple[str, str]:
        self.git("checkout", "-q", "-b", "upstream", "main")
        self.at(0)
        first = self.commit("one.py", "1\n", "feat: one")
        middle = self.commit("two.py", "2\n", "feat: two")
        self.commit("three.py", "3\n", "feat: three")
        self.git("checkout", "-q", "feat/a")
        return first, middle

    def test_the_task_branch_moved_onto_the_middle_of_one_update_of_the_default_branch(
        self,
    ) -> None:
        first, middle = self._upstream_of_three()
        # main gains all three in one update, and the task moves to the middle later.
        self.at(10)
        self.git("update-ref", "refs/heads/main", "upstream")
        self.at(20)
        self.git("reset", "-q", "--hard", middle)
        self.assertEqual(self.leaked(), ())
        self.git("merge-base", "--is-ancestor", first, "feat/a")

    def test_the_task_branch_had_the_middle_before_the_default_branch_did(self) -> None:
        first, middle = self._upstream_of_three()
        self.at(10)
        self.git("reset", "-q", "--hard", middle)
        self.at(20)
        self.git("update-ref", "refs/heads/main", "upstream")
        self.assertEqual(set(self.leaked()), {first, middle})

    # ── ties ─────────────────────────────────────────────────────────────

    def test_a_tie_with_the_commit_made_on_the_task_branch_is_the_tasks(self) -> None:
        self.at(0)
        own = self.commit("a.py", "1\n", "feat: a")
        self.git("update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked(), (own,))

    def test_a_tie_with_the_commit_made_elsewhere_is_the_default_branchs(self) -> None:
        tree = self.main_tree()
        self.at(0)
        committed = self.commit("other.py", "1\n", "chore: main moves", cwd=tree)
        self.git("merge", "-q", "--ff-only", "main")
        self.assertEqual(self.leaked(), ())

        # Pushed to main from a detached checkout, and merged in the same second.
        self.git("checkout", "-q", "--detach", cwd=tree)
        pushed = self.commit("more.py", "2\n", "chore: main moves again", cwd=tree)
        self.git("update-ref", "refs/heads/main", pushed, cwd=tree)
        self.git("merge", "-q", "--no-edit", "main")
        self.assertEqual(self.leaked(), ())
        self.git("merge-base", "--is-ancestor", committed, "feat/a")

    def test_without_a_tie_the_earlier_branch_had_it(self) -> None:
        self.git("checkout", "-q", "-b", "scratch")
        self.at(0)
        own = self.commit("a.py", "1\n", "feat: a")
        self.git("checkout", "-q", "feat/a")
        self.at(5)
        self.git("update-ref", "refs/heads/main", own)
        self.at(10)
        # Made in the task's worktree, but main had it first.
        self.git("merge", "-q", "--ff-only", "main")
        self.assertEqual(self.leaked(), ())

    # ── no evidence ──────────────────────────────────────────────────────

    def _merge_main_after_it_moved(self) -> str:
        other = self.commit("other.py", "1\n", "chore: main moves", cwd=self.main_tree())
        self.git("merge", "-q", "--ff-only", "main")
        self.assertEqual(self.leaked(), ())
        return other

    def test_a_missing_reflog_on_the_default_branch_is_no_evidence(self) -> None:
        other = self._merge_main_after_it_moved()
        (self.repo / ".git" / "logs" / "refs" / "heads" / "main").unlink()
        self.assertEqual(self.leaked(), (other,))

    def test_a_missing_reflog_on_the_task_branch_is_no_evidence(self) -> None:
        other = self._merge_main_after_it_moved()
        (self.repo / ".git" / "logs" / "refs" / "heads" / "feat" / "a").unlink()
        self.assertEqual(self.leaked(), (other,))

    def test_a_cut_off_reflog_on_the_default_branch_is_no_evidence(self) -> None:
        other = self._merge_main_after_it_moved()
        # Drop the oldest entry, the one at the seen commit.
        self.git("reflog", "delete", "main@{1}")
        self.assertEqual(self.leaked(), (other,))

    def test_a_git_error_is_no_evidence(self) -> None:
        other = self._merge_main_after_it_moved()
        with mock.patch(
            "foreman.repo.git._first_had", return_value=None
        ):
            self.assertEqual(self.leaked(), (other,))


class OwnWorktreeLeakTests(unittest.TestCase):
    """FOR-135: a commit the HEAD reflog of the task's own worktree records as
    made there is the task's, whichever branch had it first. The task has a
    worktree of its own, and every move is at a different second (no ties).
    The control, n5 and n6 are the FOR-133 review's reproductions."""

    def setUp(self) -> None:
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.repo = Path(self._t.name) / "repo"
        self.repo.mkdir()
        self.tree = Path(self._t.name) / "task"
        self.clock = 1_700_000_000
        self.git(self.repo, "init", "-q")
        self.git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        self.git(self.repo, "config", "user.email", "t@example.com")
        self.git(self.repo, "config", "user.name", "T")
        self.commit(self.repo, "README", "chore: first")
        self.seen = head_sha(str(self.repo), "refs/heads/main")
        self.git(self.repo, "checkout", "-q", "--detach")
        self.git(self.repo, "worktree", "add", "-q", "-b", "feat/a", str(self.tree), "main")

    def git(self, cwd: Path, *args: str) -> str:
        self.clock += 10  # every move at a different second: no ties
        env = {
            **os.environ,
            "GIT_COMMITTER_DATE": f"{self.clock} +0000",
            "GIT_AUTHOR_DATE": f"{self.clock} +0000",
        }
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env
        ).stdout.strip()

    def commit(self, cwd: Path, name: str, message: str) -> str:
        (cwd / name).write_text(name)
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", message)
        return self.git(cwd, "rev-parse", "HEAD")

    def leaked(self, worktree_path: object = "task") -> tuple[str, ...]:
        tree = str(self.tree) if worktree_path == "task" else worktree_path
        return task_commits_on_default_branch(
            str(self.repo), task_branch="feat/a", default_branch="main",
            default_shas_seen=(self.seen,), worktree_path=tree,
        )

    def main_moves(self, name: str = "other.py") -> str:
        """Somebody else commits in the main checkout and puts it on main."""

        other = self.commit(self.repo, name, f"feat: {name}")
        self.git(self.repo, "update-ref", "refs/heads/main", other)
        return other

    # ── the review's reproductions ───────────────────────────────────────

    def test_control_main_moved_by_someone_else_and_merged_in_is_not_a_leak(self) -> None:
        self.commit(self.tree, "a.py", "feat: a")
        other = self.commit(self.repo, "other.py", "feat: other")
        self.git(self.repo, "update-ref", "refs/heads/main", other)
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.leaked(), ())

    def test_n5_made_detached_in_the_tasks_worktree_put_on_main_then_merged_in(self) -> None:
        self.git(self.tree, "checkout", "-q", "--detach")
        own = self.commit(self.tree, "a.py", "feat: a")
        self.git(self.tree, "update-ref", "refs/heads/main", own)
        self.git(self.tree, "checkout", "-q", "feat/a")
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.leaked(), (own,))
        # The worktree is found from the branch when the engine names none.
        self.assertEqual(self.leaked(None), (own,))

    def test_n6_made_on_another_branch_in_the_tasks_worktree_pushed_to_main_then_merged_in(
        self,
    ) -> None:
        self.git(self.tree, "checkout", "-q", "-b", "scratch")
        own = self.commit(self.tree, "a.py", "feat: a")
        self.git(self.tree, "push", "-q", ".", "scratch:main")
        self.git(self.tree, "checkout", "-q", "feat/a")
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.leaked(), (own,))

    def test_made_with_main_checked_out_in_the_tasks_worktree_then_merged_in(self) -> None:
        # main's own reflog shows it made there too: FOR-133's exception does
        # not take it from the task in a worktree of its own.
        self.git(self.tree, "checkout", "-q", "main")
        own = self.commit(self.tree, "a.py", "feat: a")
        self.git(self.tree, "checkout", "-q", "feat/a")
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.leaked(), (own,))

    def test_a_merge_commit_made_detached_in_the_tasks_worktree_put_on_main(self) -> None:
        self.git(self.tree, "checkout", "-q", "-b", "side")
        self.commit(self.tree, "b.py", "feat: b")
        self.git(self.tree, "checkout", "-q", "--detach", "main")
        self.commit(self.tree, "c.py", "feat: c")
        self.git(self.tree, "merge", "-q", "--no-edit", "side")
        merged = self.git(self.tree, "rev-parse", "HEAD")
        self.git(self.tree, "update-ref", "refs/heads/main", merged)
        self.git(self.tree, "checkout", "-q", "feat/a")
        self.git(self.tree, "merge", "-q", "--ff-only", "main")
        self.assertIn(merged, self.leaked())

    # ── bringing a default branch that moved into the task is not a leak ──

    def test_merging_main_without_commits_of_its_own(self) -> None:
        other = self.main_moves()
        self.git(self.tree, "merge", "-q", "--no-ff", "--no-edit", "main")
        self.assertEqual(self.leaked(), ())
        self.git(self.tree, "merge-base", "--is-ancestor", other, "feat/a")

    def test_merging_main_with_commits_of_its_own(self) -> None:
        self.commit(self.tree, "a.py", "feat: a")
        self.main_moves()
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self.main_moves("more.py")
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.leaked(), ())

    def test_fast_forwarding_to_main(self) -> None:
        self.main_moves()
        self.git(self.tree, "merge", "-q", "--ff-only", "main")
        self.commit(self.tree, "a.py", "feat: a")
        self.assertEqual(self.leaked(), ())

    def test_resetting_onto_main_without_commits_of_its_own(self) -> None:
        self.main_moves()
        self.git(self.tree, "reset", "-q", "--hard", "main")
        self.assertEqual(self.leaked(), ())

    def test_resetting_onto_main_with_commits_of_its_own(self) -> None:
        own = self.commit(self.tree, "a.py", "feat: a")
        self.main_moves()
        self.git(self.tree, "reset", "-q", "--hard", "main")
        self.git(self.tree, "cherry-pick", own)
        self.assertEqual(self.leaked(), ())

    def test_rebasing_onto_main_without_commits_of_its_own(self) -> None:
        self.main_moves()
        self.git(self.tree, "rebase", "-q", "main")
        self.assertEqual(self.leaked(), ())

    def test_rebasing_onto_main_with_commits_of_its_own(self) -> None:
        self.commit(self.tree, "a.py", "feat: a")
        self.commit(self.tree, "b.py", "feat: b")
        self.main_moves()
        self.git(self.tree, "rebase", "-q", "main")
        self.main_moves("more.py")
        # An editor that leaves the todo list as it is.
        with mock.patch.dict(os.environ, {"GIT_SEQUENCE_EDITOR": ":"}):
            self.git(self.tree, "rebase", "-q", "-i", "main")
        self.assertEqual(self.leaked(), ())

    def test_branch_leak_catches_rebased_commit_made_in_task_worktree_put_on_main_first(
        self,
    ) -> None:
        # Interactive rebase (git 2.25 and 2.26+) writes distinct start/pick ops:
        # a commit picked in the task's worktree, put on main first, then merged
        # into the task branch is caught as made in the task's worktree.
        self.commit(self.tree, "a.py", "feat: a")
        base_main = self.main_moves("upstream.py")
        self.git(self.tree, "checkout", "-q", "-b", "scratch")
        with mock.patch.dict(os.environ, {"GIT_SEQUENCE_EDITOR": ":"}):
            self.git(self.tree, "rebase", "-q", "-i", "main")
        picked = self.git(self.tree, "rev-parse", "HEAD")
        self.git(self.tree, "update-ref", "refs/heads/main", picked)
        self.git(self.tree, "checkout", "-q", "feat/a")
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        leaked = self.leaked()
        self.assertIn(picked, leaked)
        self.assertNotIn(base_main, leaked)

    def test_git_2_26_rebase_picks_count_as_made_in_worktree_while_start_does_not(
        self,
    ) -> None:
        # Non-interactive `git rebase` on git 2.26+ writes `rebase (start)` for
        # the upstream commit it moves onto and `rebase (pick|reword|edit|
        # squash|fixup|continue)` for the commits it builds there.
        from foreman.repo.git import _parse_reflog_entry, _surely_makes_commit

        for op in (
            "rebase (pick)",
            "rebase (reword)",
            "rebase (edit)",
            "rebase (squash)",
            "rebase (fixup)",
            "rebase (continue)",
            "rebase -i (pick)",
            "rebase -i (reword)",
            "rebase -i (edit)",
            "rebase -i (squash)",
            "rebase -i (fixup)",
            "rebase -i (continue)",
        ):
            parsed = _parse_reflog_entry(
                f"{'1' * 40} HEAD@{{1700000100}} {op}: feat: picked"
            )
            assert parsed is not None
            self.assertTrue(_surely_makes_commit(parsed), op)

        for start_op in ("rebase (start)", "rebase -i (start)", "rebase"):
            parsed = _parse_reflog_entry(
                f"{'2' * 40} HEAD@{{1700000100}} {start_op}: checkout main"
            )
            assert parsed is not None
            self.assertFalse(_surely_makes_commit(parsed), start_op)

        # End-to-end with git 2.26+ HEAD reflog lines: picked commit put on
        # main first is caught; the upstream `rebase (start)` commit is not.
        other = self.main_moves("upstream2.py")
        self.git(self.tree, "checkout", "-q", "--detach", "main")
        picked = self.commit(self.tree, "rebased.py", "feat: rebased")
        self.git(self.repo, "update-ref", "refs/heads/main", picked)
        self.git(self.tree, "checkout", "-q", "feat/a")
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        head_log = Path(self.git(self.tree, "rev-parse", "--absolute-git-dir")) / "logs" / "HEAD"
        head_log.write_text(
            f"{self.seen} {other} Test <t@example.com> 1700000020 +0000\t"
            "rebase (start): checkout main\n"
            f"{other} {picked} Test <t@example.com> 1700000030 +0000\t"
            "rebase (pick): feat: rebased\n",
            encoding="utf-8",
        )
        leaked = self.leaked()
        self.assertIn(picked, leaked)
        self.assertNotIn(other, leaked)

    def test_pulling_main_with_rebase_with_commits_of_its_own(self) -> None:
        # git 2.25 writes the start as ``pull ...: checkout <main's tip>``.
        self.commit(self.tree, "a.py", "feat: a")
        self.main_moves()
        self.git(self.tree, "pull", "-q", "--rebase", ".", "main")
        self.assertEqual(self.leaked(), ())

    def test_pulling_main_with_a_merge_with_commits_of_its_own(self) -> None:
        self.commit(self.tree, "a.py", "feat: a")
        self.main_moves()
        self.git(self.tree, "pull", "-q", "--no-rebase", "--no-edit", ".", "main")
        self.assertEqual(self.leaked(), ())

    # ── where the rule does not apply: FOR-133's rule as it is ───────────

    def test_no_worktree_of_its_own_a_commit_made_in_the_main_checkout_by_somebody_else(
        self,
    ) -> None:
        self.git(self.repo, "worktree", "remove", "--force", str(self.tree))
        self.git(self.repo, "checkout", "-q", "feat/a")
        self.commit(self.repo, "a.py", "feat: a")
        # Somebody else commits on main in the same checkout, and the task merges it.
        self.git(self.repo, "checkout", "-q", "main")
        other = self.commit(self.repo, "other.py", "chore: operator")
        self.git(self.repo, "checkout", "-q", "feat/a")
        self.git(self.repo, "merge", "-q", "--no-edit", "main")
        self.git(self.repo, "merge-base", "--is-ancestor", other, "feat/a")
        self.assertEqual(self.leaked(str(self.repo)), ())
        self.assertEqual(self.leaked(None), ())

    def test_no_worktree_of_its_own_a_leak_is_still_found(self) -> None:
        self.git(self.repo, "worktree", "remove", "--force", str(self.tree))
        self.git(self.repo, "checkout", "-q", "feat/a")
        own = self.commit(self.repo, "a.py", "feat: a")
        self.git(self.repo, "update-ref", "refs/heads/main", own)
        self.assertEqual(self.leaked(str(self.repo)), (own,))

    def _drop_head_reflog(self) -> None:
        log = Path(self.git(self.tree, "rev-parse", "--absolute-git-dir")) / "logs" / "HEAD"
        self.assertTrue(log.is_file())
        log.unlink()

    def test_a_worktree_with_no_head_reflog_merging_main_is_not_a_leak(self) -> None:
        self.commit(self.tree, "a.py", "feat: a")
        self.main_moves()
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self._drop_head_reflog()
        self.assertEqual(self.leaked(), ())

    def test_a_worktree_with_no_head_reflog_falls_back_to_the_times(self) -> None:
        own = self.commit(self.tree, "a.py", "feat: a")
        self.git(self.tree, "update-ref", "refs/heads/main", own)
        self._drop_head_reflog()
        self.assertEqual(self.leaked(), (own,))
        # n5 without the evidence: main had it first, so FOR-133's rule
        # counts it main's own.
        self.git(self.tree, "checkout", "-q", "--detach")
        detached = self.commit(self.tree, "b.py", "feat: b")
        self.git(self.tree, "update-ref", "refs/heads/main", detached)
        self.git(self.tree, "checkout", "-q", "feat/a")
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self._drop_head_reflog()
        self.assertEqual(self.leaked(), (own,))

    def test_a_worktree_path_that_is_gone_falls_back_to_the_times(self) -> None:
        self.commit(self.tree, "a.py", "feat: a")
        self.main_moves()
        self.git(self.tree, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.leaked(str(Path(self._t.name) / "gone")), ())


if __name__ == "__main__":
    unittest.main()


class FollowBranchInCheckoutTests(unittest.TestCase):
    """A checkout on a branch merged into elsewhere is brought along (ADR-0031)."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        root = Path(self._temp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q")
        self.git(self.repo, "checkout", "-q", "-b", "main")
        self.git(self.repo, "config", "user.email", "git-tests@example.com")
        self.git(self.repo, "config", "user.name", "Git Tests")
        self.write(self.repo, "a.txt", "a\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-q", "-m", "one")
        self.first = self.git(self.repo, "rev-parse", "HEAD")
        # Another worktree on the same branch, as the engine's integration tree is.
        self.other = root / "other"
        self.git(self.repo, "worktree", "add", "-q", "--force", str(self.other), "main")

    @staticmethod
    def git(where: Path, *args: str) -> str:
        result = subprocess.run(["git", *args], cwd=where, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    @staticmethod
    def write(where: Path, name: str, content: str) -> None:
        (where / name).write_text(content, encoding="utf-8")

    def commit_elsewhere(self, name: str, content: str) -> str:
        self.write(self.other, name, content)
        self.git(self.other, "add", ".")
        self.git(self.other, "commit", "-q", "-m", f"add {name}")
        return self.git(self.other, "rev-parse", "HEAD")

    def status(self) -> str:
        return self.git(self.repo, "status", "--porcelain")

    def test_a_clean_checkout_is_brought_to_the_new_commit(self) -> None:
        sha = self.commit_elsewhere("b.txt", "b\n")
        self.assertIn("D  b.txt", self.status())

        followed = follow_branch_in_checkout(self.repo, "main", sha)

        self.assertEqual((followed.state, followed.from_sha), ("updated", self.first))
        self.assertEqual((self.repo / "b.txt").read_text(encoding="utf-8"), "b\n")
        self.assertEqual(self.status(), "")

    def test_a_checkout_several_merges_behind_is_brought_along_in_one_step(self) -> None:
        self.commit_elsewhere("b.txt", "b\n")
        sha = self.commit_elsewhere("c.txt", "c\n")

        followed = follow_branch_in_checkout(self.repo, "main", sha)

        self.assertEqual((followed.state, followed.from_sha), ("updated", self.first))
        self.assertTrue((self.repo / "c.txt").is_file())
        self.assertEqual(self.status(), "")

    def test_a_persons_edits_and_untracked_files_are_kept(self) -> None:
        sha = self.commit_elsewhere("b.txt", "b\n")
        self.write(self.repo, "a.txt", "a, edited\n")
        self.write(self.repo, "notes.txt", "mine\n")

        followed = follow_branch_in_checkout(self.repo, "main", sha)

        self.assertEqual(followed.state, "updated")
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "a, edited\n")
        self.assertEqual((self.repo / "notes.txt").read_text(encoding="utf-8"), "mine\n")
        self.assertTrue((self.repo / "b.txt").is_file())

    def test_an_update_that_would_overwrite_a_persons_file_changes_nothing(self) -> None:
        sha = self.commit_elsewhere("b.txt", "b\n")
        self.write(self.repo, "b.txt", "mine\n")
        before = self.status()

        followed = follow_branch_in_checkout(self.repo, "main", sha)

        self.assertEqual(followed.state, "left")
        self.assertIn("b.txt", followed.reason)
        self.assertEqual((self.repo / "b.txt").read_text(encoding="utf-8"), "mine\n")
        self.assertEqual(self.status(), before)

    def test_staged_changes_that_are_no_commit_are_left_alone(self) -> None:
        sha = self.commit_elsewhere("b.txt", "b\n")
        self.write(self.repo, "a.txt", "staged\n")
        self.git(self.repo, "add", "a.txt")

        followed = follow_branch_in_checkout(self.repo, "main", sha)

        self.assertEqual(followed.state, "left")
        self.assertIn("staged", followed.reason)
        self.assertFalse((self.repo / "b.txt").exists())

    def test_a_checkout_on_another_branch_or_already_current_is_not_touched(self) -> None:
        sha = self.commit_elsewhere("b.txt", "b\n")
        self.git(self.repo, "checkout", "-q", "-f", "main")
        self.assertEqual(follow_branch_in_checkout(self.repo, "main", sha).state, "current")

        self.git(self.repo, "checkout", "-q", "-b", "mine")
        later = self.commit_elsewhere("c.txt", "c\n")
        self.assertEqual(follow_branch_in_checkout(self.repo, "main", later).state, "other_branch")
        self.assertFalse((self.repo / "c.txt").exists())
