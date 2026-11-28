"""Write scope, after the FOR-117 review: a stale start head, a lost rename, files others left."""

from __future__ import annotations

import unittest
from dataclasses import replace

import test_write_scope as base
from foreman.definitions import gate_steps
from foreman.engine.results import AgentExecutionResult
from foreman.history.write_scope import PAYLOAD_PATHS
from foreman.mutations import Mutations
from foreman.repo.git import (
    GitError,
    head_sha,
    is_ancestor,
    own_commit_changes,
    own_commit_paths,
    uncommitted_snapshot,
)
from foreman.runner.process import EngineShutdown

APPROVE = lambda **_: AgentExecutionResult(outcome="approved", detail="ok")  # noqa: E731


class ReviewFixTests(base.WriteScopeEngineTests):
    # Do not rerun the parent's tests.
    for _name in [n for n in dir(base.WriteScopeEngineTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def cut_off_developer(self, files):
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, files)
                raise EngineShutdown("stop")
            return run
        return developer

    # 1. A stale start head
    def test_a_start_head_does_not_survive_a_block_and_unblock(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        def review_cut(**_):
            raise EngineShutdown("engine stops during review")

        store, task, executor = self.run_task(
            "all", developer, handlers={("code_reviewer", 1): review_cut}, interrupts=(EngineShutdown,)
        )
        cut = store.get_task(task.id)
        self.assertEqual(cut.step_start_step, "review")
        blocked = Mutations(store, via="cli").block_task(cut, "wait for me")
        self.assertEqual(blocked.status, "blocked", blocked.block_requested)
        self.assertIsNone(store.get_task(task.id).step_start_step, "a person's Block keeps it")
        Mutations(store, via="cli").unblock_task(blocked)
        self.assertIsNone(store.get_task(task.id).step_start_step)

        def developer2(*, task, prompt, carried_output):
            self.commit_in(self.repo_path, task, {"src/feature.py": "new work\n"}, message="feat: more")
            return AgentExecutionResult(outcome="done", detail="Done.")

        executor.handlers[("developer", 2)] = developer2
        executor.handlers[("code_reviewer", 2)] = APPROVE
        self.again()
        self.assertEqual(self.violations(store, task), [], "the developer's commit blamed on the reviewer")

    def test_an_unblock_of_any_block_drops_the_start_head(self) -> None:
        store, task, _ = self.run_task(
            ("*.txt",), self.cut_off_developer({"ready.txt": "ok\n"}), interrupts=(EngineShutdown,)
        )
        stopped = store.get_task(task.id)
        self.assertEqual(stopped.step_start_step, "develop")
        stopped.status = "blocked"
        stopped.blocked_reason = "a limit"
        store.save_task(stopped)
        Mutations(store, via="cli").unblock_task(stopped)
        fresh = store.get_task(task.id)
        self.assertIsNone(fresh.step_start_step)
        self.assertIsNone(fresh.step_start_head)
        self.assertIsNone(fresh.step_start_dirty)

    def test_a_step_cut_off_by_an_error_that_blocks_is_checked_at_the_block(self) -> None:
        store, task, _ = self.run_task(
            ("*.txt",), self.cut_off_developer({"src/a.py": "x\n"}), interrupts=(EngineShutdown,)
        )
        self.orchestrator.block_task_for_error(task.id, "git broke")
        blocked = store.get_task(task.id)
        self.assertEqual(blocked.status, "blocked")
        self.assertIn("git broke", blocked.blocked_reason)
        self.assertIn("src/a.py", blocked.blocked_reason)
        self.assertIsNone(blocked.step_start_step)
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["paths"], ["src/a.py"])
        self.assertEqual(event.payload["detail"], blocked.blocked_reason)

    def test_a_role_whose_scope_became_all_drops_a_stored_start_head(self) -> None:
        store, task, executor = self.run_task(
            ("*.txt",), self.cut_off_developer({"src/a.py": "x\n"}), interrupts=(EngineShutdown,)
        )
        self.assertEqual(store.get_task(task.id).step_start_step, "develop")
        self.orchestrator.roles["developer"] = replace(self.orchestrator.roles["developer"], write_scope="all")
        executor.handlers[("developer", 2)] = lambda **_: AgentExecutionResult(outcome="done", detail="Done.")
        executor.handlers[("code_reviewer", 1)] = APPROVE
        self.again()
        self.assertEqual(self.violations(store, task), [])
        self.assertNotEqual(store.get_task(task.id).step_start_step, "develop")

    # 2. A rename, then an edit of its destination
    def test_a_rename_then_an_edit_of_the_destination_keeps_the_source_path(self) -> None:
        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        text = "core text that is long enough to be a rename\n" * 5
        self.write_text(repo_path / "src/core.md", text)
        self.commit_all(repo_path, "seed")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        before = head_sha(str(repo_path), "HEAD")
        (repo_path / "docs").mkdir()
        self.git(repo_path, "mv", "src/core.md", "docs/core.md")
        self.commit_all(repo_path, "move")
        self.write_text(repo_path / "docs/core.md", text + "more\n")
        self.commit_all(repo_path, "edit")
        after = head_sha(str(repo_path), "HEAD")
        paths = own_commit_paths(str(repo_path), before=before, after=after, default_branch="main")
        self.assertEqual(sorted(paths), ["docs/core.md", "src/core.md"])
        changes = {c.path: c.status for c in own_commit_changes(str(repo_path), before=before, after=after, default_branch="main")}
        self.assertEqual(changes["src/core.md"], "deleted")

    def test_a_move_out_of_scope_then_an_edit_is_caught_in_the_engine(self) -> None:
        text = "core text that is long enough to be a rename\n" * 5

        def prepare(repo_path):
            self.write_text(repo_path / "src/core.md", text)
            self.commit_all(repo_path, "seed")

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.work_dir(task, repo_path)
                (tree / "docs").mkdir(exist_ok=True)
                self.git(tree, "mv", "src/core.md", "docs/core.md")
                self.commit_all(tree, "move")
                self.write_text(tree / "docs/core.md", text + "x\n")
                self.write_text(tree / "docs/ready.txt", "x\n")
                self.commit_all(tree, "edit")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(("docs/**",), developer, prepare=prepare)
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["paths"], ["src/core.md"])

    # 3. Files other steps left
    def test_a_developers_leftover_file_does_not_block_the_sandboxed_reviewer(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                self.write_text(tree / "notes-scratch.md", "scratch\n")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task("all", developer, handlers={("code_reviewer", 1): APPROVE})
        self.assertEqual(self.violations(store, task), [])

    def test_a_file_that_was_loose_before_a_step_is_not_its_but_a_changed_one_is(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                self.write_text(tree / "src/old.py", "v1\n")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, executor = self.run_task(
            ("*.txt",), developer, handlers={("developer", 2): None}
        )
        (first,) = self.violations(store, task)
        self.assertEqual(first.payload["uncommitted_paths"], ["src/old.py"])

        def second(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.assertTrue((tree / "src/old.py").exists())
            self.write_text(tree / "src/old.py", "v2\n")
            return AgentExecutionResult(outcome="done", detail="Done.")

        executor.handlers[("developer", 2)] = second
        Mutations(store, via="cli").unblock_task(store.get_task(task.id))
        self.again()
        events = self.violations(store, task)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[-1].payload["uncommitted_paths"], ["src/old.py"])

    def test_the_snapshot_of_uncommitted_files_carries_a_hash_of_each(self) -> None:
        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "a.txt", "one\n")
        first = uncommitted_snapshot(str(repo_path))
        self.assertEqual(list(first), ["a.txt"])
        self.write_text(repo_path / "a.txt", "two\n")
        self.assertNotEqual(uncommitted_snapshot(str(repo_path)), first)

    # 4. Accepted files
    def test_files_left_uncommitted_and_accepted_by_an_unblock_do_not_block_again(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                self.write_text(tree / "src/loose.py", "loose\n")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        def second(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.write_text(tree / "more.txt", "ok\n")
            self.git(tree, "add", "more.txt")
            self.git(tree, "commit", "-q", "-m", "feat: more (only the in-scope file)")
            return AgentExecutionResult(outcome="done", detail="Done.")

        store, task, executor = self.run_task(
            ("*.txt",), developer, handlers={("developer", 2): second, ("code_reviewer", 2): APPROVE}
        )
        blocked = store.get_task(task.id)
        self.assertIn("uncommitted", blocked.blocked_reason)
        self.assertIn("commit or remove them", blocked.blocked_reason)
        Mutations(store, via="cli").unblock_task(blocked)
        self.again()
        self.assertEqual(len(self.violations(store, task)), 1, "an accepted file blocked again")

    # 5. A merge that keeps none of the default branch's change
    def test_a_merge_with_strategy_ours_counts_what_the_default_branch_changed(self) -> None:
        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "src/x.py", "v1\n")
        self.write_text(repo_path / "src/y.py", "v1\n")
        self.commit_all(repo_path, "seed")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        before = head_sha(str(repo_path), "HEAD")
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "src/x.py", "v2 security fix\n")
        self.commit_all(repo_path, "main: fix")
        self.git(repo_path, "checkout", "-q", "feat/x")
        self.git(repo_path, "merge", "-s", "ours", "--no-edit", "main")
        after = head_sha(str(repo_path), "HEAD")
        paths = own_commit_paths(str(repo_path), before=before, after=after, default_branch="main")
        self.assertEqual(paths, ["src/x.py"])

    def test_a_clean_merge_of_the_default_branch_still_adds_nothing(self) -> None:
        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "src/x.py", "v1\n")
        self.commit_all(repo_path, "seed")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        before = head_sha(str(repo_path), "HEAD")
        self.write_text(repo_path / "docs/own.md", "own\n")
        self.commit_all(repo_path, "own")
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "src/x.py", "v2\n")
        self.commit_all(repo_path, "main: fix")
        self.git(repo_path, "checkout", "-q", "feat/x")
        self.git(repo_path, "merge", "--no-edit", "main")
        after = head_sha(str(repo_path), "HEAD")
        paths = own_commit_paths(str(repo_path), before=before, after=after, default_branch="main")
        self.assertEqual(paths, ["docs/own.md"])

    # 7. Smaller
    def test_the_paths_an_event_lists_are_capped_and_counted(self) -> None:
        count = PAYLOAD_PATHS + 50

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {f"src/f{i:04}.py": "x\n" for i in range(count)})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(("*.txt",), developer)
        (event,) = self.violations(store, task)
        self.assertEqual(len(event.payload["paths"]), PAYLOAD_PATHS)
        self.assertEqual(event.payload["path_count"], count)
        self.assertEqual(len(event.payload["committed_paths"]), PAYLOAD_PATHS)
        Mutations(store, via="cli").unblock_task(store.get_task(task.id))
        unblocked = [e for e in store.list_events(task_id=task.id) if e.event_type == "human.task_unblocked"]
        accepted = unblocked[-1].payload["accepted_write_scope"]
        self.assertEqual(len(accepted["paths"]), PAYLOAD_PATHS)
        self.assertEqual(accepted["path_count"], count)

    def test_write_scope_block_no_longer_lives_with_the_gate_steps(self) -> None:
        self.assertFalse(hasattr(gate_steps, "write_scope_block"))

    def test_is_ancestor_raises_on_a_git_error(self) -> None:
        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        head = head_sha(str(repo_path), "HEAD")
        self.assertTrue(is_ancestor(str(repo_path), head, head))
        with self.assertRaises(GitError):
            is_ancestor(str(repo_path), "no-such-revision", head)

    def test_a_write_scope_in_a_nested_table_is_refused(self) -> None:
        text = base.shipped_role("developer")
        text = "\n".join(l for l in text.splitlines() if not l.startswith("write_scope")) + "\n"
        broken = text + '\n[agent.extra]\nwrite_scope = "none"\n'
        with self.assertRaisesRegex(base.RoleLoadError, r"write_scope is set in \[agent\.extra\]"):
            base.load_role_text(broken, base.Path("r.toml"))


if __name__ == "__main__":
    unittest.main()
