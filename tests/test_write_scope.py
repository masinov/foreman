"""A role's write scope: parsed, and a step's own commits checked against it (ADR-0041 section 5)."""

from __future__ import annotations

import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from foreman.definitions.roles import RoleLoadError, load_roles, load_role_text, paths_outside_scope
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.runner.process import EngineShutdown
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor
from test_project_definitions import shipped_role


def _with_scope(text: str, line: str) -> str:
    return text.replace('permission_mode = "bypassPermissions"', f'permission_mode = "bypassPermissions"\n{line}', 1)


class WriteScopeParsingTests(unittest.TestCase):
    def load(self, role: str, line: str | None):
        text = shipped_role(role)
        text = "\n".join(l for l in text.splitlines() if not l.startswith("write_scope")) + "\n"
        if line is not None:
            text = _with_scope(text, line)
        return load_role_text(text, Path(f"{role}.toml"))

    def test_a_role_without_one_loads_unchanged(self) -> None:
        self.assertIsNone(self.load("developer", None).write_scope)

    def test_none_all_and_a_list_of_patterns(self) -> None:
        self.assertEqual(self.load("developer", 'write_scope = "none"').write_scope, "none")
        self.assertEqual(self.load("developer", 'write_scope = "all"').write_scope, "all")
        self.assertEqual(
            self.load("developer", 'write_scope = ["docs/**", "*.md"]').write_scope, ("docs/**", "*.md")
        )

    def test_a_word_other_than_none_or_all_is_refused(self) -> None:
        with self.assertRaisesRegex(RoleLoadError, "write_scope must be"):
            self.load("developer", 'write_scope = "docs"')
        with self.assertRaisesRegex(RoleLoadError, "write_scope must be"):
            self.load("developer", "write_scope = 3")

    def test_an_empty_list_is_refused(self) -> None:
        with self.assertRaisesRegex(RoleLoadError, "lists no path pattern"):
            self.load("developer", "write_scope = []")

    def test_a_pattern_is_validated_as_a_path_group_pattern_is(self) -> None:
        for bad in ('"/abs/**"', '"../up"', '"!neg"', '"a//b"', "3"):
            with self.subTest(bad=bad), self.assertRaisesRegex(RoleLoadError, "write_scope"):
                self.load("developer", f"write_scope = [{bad}]")

    def test_a_role_that_never_works_on_the_branch_may_only_write_none(self) -> None:
        for run_scope in ("none", "sandbox"):
            for scope in ('"all"', '["docs/**"]'):
                text = _with_scope(
                    "\n".join(l for l in shipped_role("triage_reviewer").splitlines() if not l.startswith("write_scope")),
                    f'run_scope = "{run_scope}"\nwrite_scope = {scope}',
                )
                with self.subTest(run_scope=run_scope, scope=scope), self.assertRaisesRegex(
                    RoleLoadError, f"write_scope is not none, but agent.run_scope is {run_scope}"
                ):
                    load_role_text(text, Path("r.toml"))

    def test_the_shipped_roles_declare_their_scope(self) -> None:
        roles = load_roles()
        self.assertEqual(roles["developer"].write_scope, "all")
        for reviewer in ("code_reviewer", "triage_reviewer", "frontier_reviewer", "security_reviewer"):
            self.assertEqual(roles[reviewer].write_scope, "none", reviewer)

    def test_paths_outside_a_scope(self) -> None:
        self.assertEqual(paths_outside_scope("all", ["a", "b"]), [])
        self.assertEqual(paths_outside_scope("none", ["a", "a", "b"]), ["a", "b"])
        self.assertEqual(
            paths_outside_scope(("docs/**", "*.md"), ["docs/x/y.txt", "src/a.py", "README.md", "src/a.py"]),
            ["src/a.py"],
        )


class OwnCommitPathsTests(OrchestratorTestCase):
    def test_an_agents_merge_of_the_default_branch_and_its_commits_are_not_the_steps_own(self) -> None:
        from foreman.repo.git import head_sha, own_commit_paths

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        before = head_sha(str(repo_path), "HEAD")
        self.write_text(repo_path / "own.txt", "own\n")
        self.commit_all(repo_path, "feat: own")
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "ops/ops.py", "ops\n")
        self.commit_all(repo_path, "chore: main moves")
        self.git(repo_path, "checkout", "-q", "feat/x")
        self.git(repo_path, "merge", "--no-edit", "main")
        self.write_text(repo_path / "after.txt", "after\n")
        self.commit_all(repo_path, "feat: after the merge")
        after = head_sha(str(repo_path), "HEAD")

        self.assertEqual(
            own_commit_paths(str(repo_path), before=before, after=after, default_branch="main"),
            ["own.txt", "after.txt"],
        )
        # A branch that had no head yet: everything on it the default branch lacks.
        self.assertEqual(
            own_commit_paths(str(repo_path), before=None, after=after, default_branch="main"),
            ["own.txt", "after.txt"],
        )


class WriteScopeEngineTests(OrchestratorTestCase):
    def run_task(self, scope, handler, *, prepare=None, seed=None, handlers=None, interrupts=()):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        if prepare is not None:
            prepare(repo_path)
        roles = dict(self.roles)
        roles["developer"] = replace(roles["developer"], write_scope=scope)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, _, task = self.seed_project(
            store, repo_path=repo_path, branch_name="feat/task-1" if seed else None
        )
        project.settings["completion_guard_enabled"] = False
        store.save_project(project)
        if seed is not None:
            seed(repo_path, store, project, task)
        executor = ScriptedAgentExecutor(
            {
                ("developer", 1): handler(repo_path),
                ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="error", detail="stop here"),
                **(handlers or {}),
            }
        )
        orchestrator = ForemanOrchestrator(
            store, roles=roles, workflows=self.workflows, agent_executor=executor
        )
        self.project_id = project.id
        self.repo_path = repo_path
        self.orchestrator = orchestrator
        self.again = lambda: orchestrator.run_project(project.id)
        try:
            orchestrator.run_project(project.id)
        except BaseException as exc:  # noqa: BLE001 - a test stops the engine on purpose
            if not isinstance(exc, interrupts):
                raise
        return store, task, executor

    def violations(self, store, task):
        return [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.write_scope_violation"]

    def commit_in(self, repo_path, task, files: dict[str, str], message="feat: work"):
        tree = self.work_dir(task, repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        self.commit_all(tree, message)
        return tree

    def test_a_step_inside_its_scope_continues(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n", "docs/a.md": "a\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, executor = self.run_task(("*.txt", "docs/**"), developer)
        self.assertEqual(self.violations(store, task), [])
        self.assertGreaterEqual(executor.call_counts.get("code_reviewer", 0), 1)
        self.assertNotIn("write scope", store.get_task(task.id).blocked_reason or "")

    def test_a_step_outside_its_scope_blocks_the_task(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                files = {"ready.txt": "ok\n", **{f"src/m{i:02}.py": "x\n" for i in range(12)}}
                self.commit_in(repo_path, task, files)
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, executor = self.run_task(("*.txt",), developer)
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "blocked")
        self.assertEqual(executor.call_counts.get("code_reviewer", 0), 0)
        reason = stored.blocked_reason
        self.assertIn("'developer'", reason)
        self.assertIn("'*.txt'", reason)
        self.assertIn("src/m00.py", reason)
        self.assertIn("src/m09.py", reason)
        self.assertNotIn("src/m10.py", reason)
        self.assertIn("and 2 more", reason)
        self.assertNotIn("ready.txt", reason)
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["role"], "developer")
        self.assertEqual(event.payload["write_scope"], ["*.txt"])
        self.assertEqual(event.payload["paths"], [f"src/m{i:02}.py" for i in range(12)])
        # A line in the Activity: the system run that blocked the task.
        runs = [r for r in store.list_runs(task_id=task.id) if r.outcome == "blocked" and r.outcome_detail == reason]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].workflow_step, "develop")

    def test_a_role_that_changes_nothing_is_blocked_by_a_commit(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task("none", developer)
        self.assertEqual(store.get_task(task.id).status, "blocked")
        self.assertEqual(self.violations(store, task)[0].payload["paths"], ["ready.txt"])

    def test_unblocking_accepts_the_commits_and_starts_the_workflow_over(self) -> None:
        from foreman.mutations.tasks import TaskMutations

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n", "src/a.py": "x\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        def second(*, task, prompt, carried_output):
            self.commit_in(self.repo_path, task, {"more.txt": "ok\n"}, message="feat: more")
            return AgentExecutionResult(outcome="done", detail="Done.")

        store, task, executor = self.run_task(("*.txt",), developer, handlers={
            ("developer", 2): second,
            ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="error", detail="stop here"),
        })
        blocked = store.get_task(task.id)
        self.assertEqual(blocked.status, "blocked")
        self.assertIn("accepts those commits and files and starts the workflow over", blocked.blocked_reason)
        # The check that blocked it consumed the start.
        self.assertIsNone(blocked.step_start_head)
        (violation,) = self.violations(store, task)

        TaskMutations(store, via="cli").unblock_task(blocked)
        fresh = store.get_task(task.id)
        # The workflow starts over; the commits are accepted, not checked again.
        self.assertIsNone(fresh.workflow_current_step)
        self.assertIsNone(fresh.step_start_head)
        self.assertIsNone(fresh.step_start_step)
        (event,) = [e for e in store.list_events(task_id=task.id) if e.event_type == "human.task_unblocked"]
        accepted = event.payload["accepted_write_scope"]
        self.assertEqual(accepted["paths"], ["src/a.py"])
        self.assertEqual(accepted["to_sha"], violation.payload["to_sha"])

        self.again()
        self.assertEqual(len(self.violations(store, task)), 1)
        self.assertEqual(executor.call_counts["developer"], 2)
        self.assertGreaterEqual(executor.call_counts.get("code_reviewer", 0), 1)

    def test_the_words_say_what_unblocking_does(self) -> None:
        root = Path(__file__).resolve().parents[1]
        base = (root / "foreman/engine/workflow_runner/base.py").read_text()
        self.assertIn("Unblocking accepts the commits and files and starts the", base)
        manual = (root / "docs/MANUAL.md").read_text()
        self.assertIn("**Unblocking accepts those commits\nand files**", manual)
        self.assertIn("the step does not run again on its own", manual)
        self.assertNotIn("Merge commits and commits the default", manual)

    def test_commits_the_engines_branch_sync_brings_in_are_not_counted(self) -> None:
        for name, own_commit_first in (("a merge commit", True), ("a fast-forward", False)):
            with self.subTest(name):
                def seed(repo_path, store, project, task):
                    self.git(repo_path, "checkout", "-q", "-b", task.branch_name)
                    if own_commit_first:
                        self.write_text(repo_path / "earlier.txt", "own work before the step\n")
                        self.commit_all(repo_path, "feat: earlier work")
                    self.git(repo_path, "checkout", "-q", "main")
                    self.write_text(repo_path / "operator/ops.py", "ops\n")
                    self.commit_all(repo_path, "chore: main moves, outside the scope")
                    self.git(repo_path, "checkout", "-q", "--detach", "main")

                def developer(repo_path):
                    def run(*, task, prompt, carried_output):
                        tree = self.work_dir(task, repo_path)
                        # The engine refreshed the branch before this step.
                        self.assertTrue((tree / "operator/ops.py").exists())
                        self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                        return AgentExecutionResult(outcome="done", detail="Done.")
                    return run

                store, task, executor = self.run_task(("*.txt",), developer, seed=seed)
                self.assertEqual(self.violations(store, task), [])
                self.assertGreaterEqual(executor.call_counts.get("code_reviewer", 0), 1)

    def test_a_merge_of_a_default_branch_that_moved_during_the_step_is_not_counted(self) -> None:
        """FOR-118: once not blocked as a leak, the merge reaches the write-scope check."""

        for name, own_commit_first in (("a merge commit", True), ("a fast-forward", False)):
            with self.subTest(name):
                def developer(repo_path, own_commit_first=own_commit_first):
                    def run(*, task, prompt, carried_output):
                        tree = self.work_dir(task, repo_path)
                        if own_commit_first:
                            self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                        # main moves during the step, outside the scope.
                        self.git(repo_path, "checkout", "-q", "--detach", "main")
                        self.write_text(repo_path / "operator/ops.py", "ops\n")
                        self.commit_all(repo_path, "chore: main moves, outside the scope")
                        self.git(repo_path, "update-ref", "refs/heads/main", "HEAD")
                        self.git(tree, "merge", "-q", "--no-edit", "main")
                        if not own_commit_first:
                            self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                        self.assertTrue((tree / "operator/ops.py").exists())
                        return AgentExecutionResult(outcome="done", detail="Done.")
                    return run

                store, task, executor = self.run_task(("*.txt",), developer)
                self.assertEqual(self.violations(store, task), [])
                self.assertEqual(
                    [
                        e
                        for e in store.list_events(task_id=task.id)
                        if e.event_type == "engine.branch_violation"
                    ],
                    [],
                )
                self.assertGreaterEqual(executor.call_counts.get("code_reviewer", 0), 1)

    def test_a_step_that_changes_what_main_brought_in_is_still_checked(self) -> None:
        def seed(repo_path, store, project, task):
            self.git(repo_path, "checkout", "-q", "-b", task.branch_name)
            self.git(repo_path, "checkout", "-q", "main")
            self.write_text(repo_path / "operator/ops.py", "ops\n")
            self.commit_all(repo_path, "chore: main moves")
            self.git(repo_path, "checkout", "-q", "--detach", "main")

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"operator/ops.py": "edited by the step\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(("*.txt",), developer, seed=seed)
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["paths"], ["operator/ops.py"])

    def test_a_rename_out_of_scope_is_caught_by_either_path(self) -> None:
        def prepare(repo_path):
            self.write_text(repo_path / "docs/guide.md", "guide text that is long enough to be a rename\n" * 5)
            self.write_text(repo_path / "src/core.md", "core text that is long enough to be a rename\n" * 5)
            self.commit_all(repo_path, "docs: seed")

        cases = {
            "into": ("docs/guide.md", "src/guide.md", "src/guide.md"),
            "out of": ("src/core.md", "docs/core.md", "src/core.md"),
        }
        for name, (old, new, offending) in cases.items():
            with self.subTest(name):
                def developer(repo_path, old=old, new=new):
                    def run(*, task, prompt, carried_output):
                        tree = self.work_dir(task, repo_path)
                        (tree / new).parent.mkdir(parents=True, exist_ok=True)
                        self.git(tree, "mv", old, new)
                        self.commit_all(tree, "refactor: move")
                        return AgentExecutionResult(outcome="done", detail="Done.")
                    return run

                store, task, _ = self.run_task(("docs/**",), developer, prepare=prepare)
                self.assertEqual(store.get_task(task.id).status, "blocked")
                (event,) = self.violations(store, task)
                self.assertEqual(event.payload["paths"], [offending])



class WriteScopeReviewTests(WriteScopeEngineTests):
    """The FOR-114 review: merges, a cut-off step, rewritten history, loose files."""

    def seed_branch(self, *files: tuple[str, str]):
        def seed(repo_path, store, project, task):
            self.git(repo_path, "checkout", "-q", "-b", task.branch_name)
            for name, text in files:
                self.write_text(repo_path / name, text)
                self.commit_all(repo_path, f"feat: {name}")
            self.git(repo_path, "checkout", "-q", "--detach", "main")
        return seed

    def test_an_edit_inside_a_merge_of_a_side_branch_is_caught(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.work_dir(task, repo_path)
                self.git(tree, "checkout", "-q", "-b", "side")
                self.commit_in(repo_path, task, {"side.txt": "side\n"}, message="feat: side")
                self.git(tree, "checkout", "-q", task.branch_name)
                self.git(tree, "merge", "--no-commit", "--no-ff", "side")
                self.write_text(tree / "src/evil.py", "evil\n")
                self.commit_all(tree, "Merge side")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(("*.txt",), developer, seed=self.seed_branch())
        self.assertEqual(store.get_task(task.id).status, "blocked")
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["paths"], ["src/evil.py"])

    def test_a_conflict_resolution_in_a_merge_is_caught(self) -> None:
        def prepare(repo_path):
            self.write_text(repo_path / "src/c.py", "base\n")
            self.commit_all(repo_path, "feat: base")

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.work_dir(task, repo_path)
                self.git(tree, "switch", "-q", "-c", "side", "main")
                self.write_text(tree / "src/c.py", "side\n")
                self.commit_all(tree, "chore: side")
                self.git(tree, "switch", "-q", task.branch_name)
                merged = subprocess.run(["git", "merge", "side"], cwd=tree, capture_output=True)
                assert merged.returncode != 0, merged.stdout
                self.write_text(tree / "src/c.py", "resolved\n")
                self.commit_all(tree, "Merge side")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        seed = self.seed_branch(("src/c.py", "branch\n"))
        store, task, _ = self.run_task(("docs/**",), developer, prepare=prepare, seed=seed)
        self.assertEqual(store.get_task(task.id).status, "blocked")
        (event,) = self.violations(store, task)
        # The branch's own earlier commit is not this step's; the side branch's commit
        # and the merge's resolution are.
        self.assertEqual(event.payload["paths"], ["src/c.py"])

    def test_a_conflict_resolution_in_a_merge_of_the_default_branch_counts(self) -> None:
        from foreman.repo.git import head_sha, own_commit_changes

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "src/c.py", "base\n")
        self.commit_all(repo_path, "feat: base")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        self.write_text(repo_path / "src/c.py", "branch\n")
        self.commit_all(repo_path, "feat: branch edit")
        before = head_sha(str(repo_path), "HEAD")
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "src/c.py", "main\n")
        self.write_text(repo_path / "ops/ops.py", "ops\n")
        self.commit_all(repo_path, "chore: main moves")
        self.git(repo_path, "checkout", "-q", "feat/x")
        merged = subprocess.run(["git", "merge", "main"], cwd=repo_path, capture_output=True)
        self.assertNotEqual(merged.returncode, 0)
        self.write_text(repo_path / "src/c.py", "resolved\n")
        self.commit_all(repo_path, "Merge main")
        after = head_sha(str(repo_path), "HEAD")
        changes = own_commit_changes(str(repo_path), before=before, after=after, default_branch="main")
        self.assertEqual([(c.path, c.status) for c in changes], [("src/c.py", "modified")])

    def test_a_clean_merge_of_the_default_branch_adds_nothing(self) -> None:
        from foreman.repo.git import head_sha, own_commit_changes

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        before = head_sha(str(repo_path), "HEAD")
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "ops/ops.py", "ops\n")
        self.commit_all(repo_path, "chore: main moves")
        self.git(repo_path, "checkout", "-q", "feat/x")
        self.write_text(repo_path / "own.txt", "own\n")
        self.commit_all(repo_path, "feat: own")
        self.git(repo_path, "merge", "--no-edit", "main")
        after = head_sha(str(repo_path), "HEAD")
        changes = own_commit_changes(str(repo_path), before=before, after=after, default_branch="main")
        self.assertEqual([(c.path, c.status) for c in changes], [("own.txt", "added")])

    def test_the_default_branch_is_resolved_as_a_branch_not_a_tag(self) -> None:
        from foreman.repo.git import head_sha, own_commit_changes

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        self.write_text(repo_path / "own.txt", "own\n")
        self.commit_all(repo_path, "feat: own")
        self.git(repo_path, "tag", "main", "HEAD")  # `main` is ambiguous now
        after = head_sha(str(repo_path), "refs/heads/feat/x")
        changes = own_commit_changes(str(repo_path), before=None, after=after, default_branch="main")
        self.assertEqual([c.path for c in changes], ["own.txt"])

    def test_the_changes_keep_added_modified_and_deleted(self) -> None:
        from foreman.repo.git import head_sha, own_commit_changes

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "gone.txt", "gone\n")
        self.write_text(repo_path / "edit.txt", "one\n")
        self.commit_all(repo_path, "chore: seed")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        before = head_sha(str(repo_path), "HEAD")
        self.write_text(repo_path / "new.txt", "new\n")
        self.write_text(repo_path / "edit.txt", "two\n")
        (repo_path / "gone.txt").unlink()
        self.commit_all(repo_path, "feat: all three")
        after = head_sha(str(repo_path), "HEAD")
        changes = own_commit_changes(str(repo_path), before=before, after=after, default_branch="main")
        self.assertEqual(
            {c.path: c.status for c in changes},
            {"new.txt": "added", "edit.txt": "modified", "gone.txt": "deleted"},
        )

    def test_a_step_cut_off_before_its_check_is_checked_when_it_resumes(self) -> None:
        from foreman.runner.process import EngineShutdown

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"src/a.py": "x\n"})
                raise EngineShutdown("stop")
            return run

        def again(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="done", detail="Done.")

        store, task, executor = self.run_task(
            ("*.txt",), developer, handlers={("developer", 2): again}, interrupts=(EngineShutdown,)
        )
        stopped = store.get_task(task.id)
        self.assertEqual(stopped.step_start_step, "develop")
        self.assertEqual(self.violations(store, task), [])
        self.again()
        self.assertEqual(store.get_task(task.id).status, "blocked")
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["paths"], ["src/a.py"])

    def test_a_step_that_passes_its_check_leaves_no_start_head(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(("*.txt",), developer)
        self.assertIsNone(store.get_task(task.id).step_start_head)

    def test_a_reset_to_an_older_commit_is_blocked_as_a_rewrite(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.work_dir(task, repo_path)
                self.git(tree, "reset", "--hard", "HEAD~1")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, executor = self.run_task(
            ("*.txt",), developer, seed=self.seed_branch(("e1.txt", "1\n"), ("e2.txt", "2\n"))
        )
        self.assertEqual(store.get_task(task.id).status, "blocked")
        self.assertEqual(executor.call_counts.get("code_reviewer", 0), 0)
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["kind"], "history")
        self.assertEqual(event.payload["paths"], [])
        self.assertIn("rewrote the branch's history", store.get_task(task.id).blocked_reason)

    def test_an_amend_of_an_earlier_commit_is_blocked_as_a_rewrite(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.work_dir(task, repo_path)
                self.write_text(tree / "e1.txt", "amended\n")
                self.git(tree, "add", "-A")
                self.git(tree, "commit", "-q", "--amend", "-m", "feat: amended")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(
            ("*.txt",), developer, seed=self.seed_branch(("e1.txt", "1\n"))
        )
        self.assertEqual(store.get_task(task.id).status, "blocked")
        self.assertIn("rewrote the branch's history", store.get_task(task.id).blocked_reason)
        self.assertNotIn("paths outside", store.get_task(task.id).blocked_reason)

    def test_a_rewrite_by_a_role_with_scope_all_is_not_checked(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.work_dir(task, repo_path)
                self.git(tree, "reset", "--hard", "HEAD~1")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(
            "all", developer, seed=self.seed_branch(("e1.txt", "1\n"), ("e2.txt", "2\n"))
        )
        self.assertEqual(self.violations(store, task), [])

    def test_an_uncommitted_file_out_of_scope_blocks_the_task(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                tree = self.work_dir(task, repo_path)
                self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                self.write_text(tree / "src/loose.py", "loose\n")
                self.write_text(tree / "ignored.log", "ignored\n")
                self.write_text(tree / "also.txt", "in scope\n")
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        def prepare(repo_path):
            ignore = repo_path / ".gitignore"
            self.write_text(ignore, ignore.read_text() + "*.log\n")
            self.commit_all(repo_path, "chore: ignore logs")

        store, task, executor = self.run_task(("*.txt",), developer, prepare=prepare)
        self.assertEqual(store.get_task(task.id).status, "blocked")
        self.assertEqual(executor.call_counts.get("code_reviewer", 0), 0)
        (event,) = self.violations(store, task)
        self.assertEqual(event.payload["uncommitted_paths"], ["src/loose.py"])
        self.assertEqual(event.payload["committed_paths"], [])
        self.assertIn("uncommitted", store.get_task(task.id).blocked_reason)

    def test_uncommitted_paths_name_untracked_files_one_by_one(self) -> None:
        from foreman.repo.git import uncommitted_paths

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "a dir/new file.py", "x\n")
        self.write_text(repo_path / "README.md", "changed\n")
        self.assertEqual(sorted(uncommitted_paths(str(repo_path))), ["README.md", "a dir/new file.py"])


class WriteScopeSmallerFixesTests(unittest.TestCase):
    def test_a_write_scope_outside_agent_is_refused(self) -> None:
        text = shipped_role("developer")
        text = "\n".join(l for l in text.splitlines() if not l.startswith("write_scope")) + "\n"
        for table in ("[role]", "[completion]", "[prompt]"):
            broken = text.replace(table + "\n", table + '\nwrite_scope = "none"\n', 1)
            self.assertNotEqual(broken, text, table)
            with self.subTest(table), self.assertRaisesRegex(RoleLoadError, "write_scope is set in .*belongs in \\[agent\\]"):
                load_role_text(broken, Path("r.toml"))
        with self.assertRaisesRegex(RoleLoadError, "belongs in \\[agent\\]"):
            load_role_text('write_scope = "none"\n' + text, Path("r.toml"))

    def test_a_path_with_surrounding_whitespace_is_matched_as_written(self) -> None:
        self.assertEqual(paths_outside_scope(("docs/**",), [" docs/a.md", "docs/b.md "]), [" docs/a.md"])
        self.assertEqual(paths_outside_scope(("docs/**",), ["docs/b.md"]), [])


if __name__ == "__main__":
    unittest.main()


class StartHeadAndMergeTests(WriteScopeEngineTests):
    """The FOR-119 review (repros D and E, FOR-122): a clean merge, and a start head git lost."""

    for _name in [n for n in dir(WriteScopeEngineTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self) -> None:
        super().setUp()
        # A person's change loads the project's definitions; the test's roles carry the scope.
        patcher = mock.patch(
            "foreman.history.step_start.project_definitions",
            lambda store, project_id: SimpleNamespace(
                roles=self.orchestrator.roles, workflows=self.workflows
            ),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def cut_off_developer(self, files):
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, files)
                raise EngineShutdown("quota pause / engine stop")
            return run
        return developer

    def test_a_cut_off_steps_commit_is_checked_after_a_person_blocks_and_unblocks(self) -> None:
        from foreman.mutations import Mutations

        store, task, executor = self.run_task(
            ("*.txt",), self.cut_off_developer({"src/evil.py": "x\n"}), interrupts=(EngineShutdown,)
        )
        cut = store.get_task(task.id)
        self.assertEqual(cut.step_start_step, "develop")
        blocked = Mutations(store, via="cli").block_task(cut, "let me look")
        self.assertEqual(blocked.status, "blocked")
        self.assertIn("src/evil.py", blocked.blocked_reason)
        Mutations(store, via="cli").unblock_task(store.get_task(task.id))

        def in_scope(*, task, prompt, carried_output):
            self.commit_in(self.repo_path, task, {"ready.txt": "ok\n"})
            return AgentExecutionResult(outcome="done", detail="Done.")

        executor.handlers[("developer", 2)] = in_scope
        executor.handlers[("code_reviewer", 1)] = lambda **_: AgentExecutionResult(outcome="approved", detail="ok")
        self.again()
        paths = [p for e in self.violations(store, task) for p in e.payload["paths"]]
        self.assertIn("src/evil.py", paths, "the cut-off step's out-of-scope commit was never checked")

    def test_a_cut_off_steps_commit_is_checked_when_its_resume_hits_the_step_cap(self) -> None:
        from foreman.mutations import Mutations

        self.workflows = dict(self.workflows)
        base = self.workflows["development"]
        self.workflows["development"] = replace(
            base,
            steps=tuple(replace(s, max_visits=1) if s.id == "develop" else s for s in base.steps),
        )
        store, task, executor = self.run_task(
            ("*.txt",), self.cut_off_developer({"src/evil.py": "x\n"}), interrupts=(EngineShutdown,)
        )
        self.again()  # the resume: develop is at its cap and the task blocks
        capped = store.get_task(task.id)
        self.assertEqual(capped.status, "blocked", capped.blocked_reason)
        Mutations(store, via="cli").unblock_task(capped)

        def in_scope(*, task, prompt, carried_output):
            self.commit_in(self.repo_path, task, {"ready.txt": "ok\n"})
            return AgentExecutionResult(outcome="done", detail="Done.")

        executor.handlers[("developer", 2)] = in_scope
        executor.handlers[("developer", 3)] = in_scope
        executor.handlers[("code_reviewer", 1)] = lambda **_: AgentExecutionResult(outcome="approved", detail="ok")
        self.again()
        paths = [p for e in self.violations(store, task) for p in e.payload["paths"]]
        self.assertIn("src/evil.py", paths, "the cut-off attempt's commit escaped through the cap block")

    def test_mark_done_then_reopen_drops_the_start_head(self) -> None:
        from foreman.mutations import Mutations

        store, task, _ = self.run_task(
            ("*.txt",), self.cut_off_developer({"ready.txt": "x\n"}), interrupts=(EngineShutdown,)
        )
        cut = store.get_task(task.id)
        self.assertEqual(cut.step_start_step, "develop")
        done = Mutations(store, via="cli").complete_task(cut, "merged by hand")
        reopened = Mutations(store, via="cli").reopen_task(done)
        self.assertIsNone(store.get_task(reopened.id).step_start_head, "a reopened task keeps an old start head")

    def test_a_clean_merge_whose_result_already_holds_mains_change_is_not_blamed(self) -> None:
        from foreman.repo.git import head_sha, own_commit_paths

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "src/x.py", "a\nb\nc\nd\ne\n")
        self.commit_all(repo_path, "seed")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        # An earlier step (scope all) made the same fix main will get, and more.
        self.write_text(repo_path / "src/x.py", "A\nb\nc\nd\nE\n")
        self.commit_all(repo_path, "developer: fix and more")
        before = head_sha(str(repo_path), "HEAD")
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "src/x.py", "A\nb\nc\nd\ne\n")
        self.commit_all(repo_path, "main: the same fix")
        self.git(repo_path, "checkout", "-q", "feat/x")
        self.git(repo_path, "merge", "--no-edit", "main")  # clean
        after = head_sha(str(repo_path), "HEAD")
        self.assertEqual(self.git(repo_path, "show", "HEAD:src/x.py").stdout, "A\nb\nc\nd\nE\n")
        paths = own_commit_paths(str(repo_path), before=before, after=after, default_branch="main")
        self.assertEqual(paths, [], "a clean merge of main is blamed on the step")

    def merged(self, branch_text: str, merge_text: str | None):
        """A branch edited ``x.py`` to ``branch_text`` while main changed it; the merge has ``merge_text``."""
        from foreman.repo.git import head_sha, own_commit_paths

        repo_path, _ = self.create_workspace()
        self.initialize_repo(repo_path)
        self.write_text(repo_path / "src/x.py", "a\nb\nc\nd\ne\n")
        self.commit_all(repo_path, "seed")
        self.git(repo_path, "checkout", "-q", "-b", "feat/x")
        self.write_text(repo_path / "src/x.py", branch_text)
        self.commit_all(repo_path, "developer")
        before = head_sha(str(repo_path), "HEAD")
        self.git(repo_path, "checkout", "-q", "main")
        self.write_text(repo_path / "src/x.py", "a\nb\nc\nd\nE\n")
        self.commit_all(repo_path, "main change")
        self.git(repo_path, "checkout", "-q", "feat/x")
        subprocess.run(["git", "merge", "--no-commit", "--no-ff", "main"], cwd=repo_path, capture_output=True, check=False)
        self.write_text(repo_path / "src/x.py", merge_text)
        self.commit_all(repo_path, "Merge main")
        after = head_sha(str(repo_path), "HEAD")
        return own_commit_paths(str(repo_path), before=before, after=after, default_branch="main")

    def test_a_conflict_resolved_to_the_branchs_side_is_blamed(self) -> None:
        # Both sides changed line 5; the result keeps the branch's: main's change is dropped.
        self.assertEqual(self.merged("a\nb\nc\nd\nX\n", "a\nb\nc\nd\nX\n"), ["src/x.py"])

    def test_a_merge_that_drops_mains_change_without_a_conflict_is_blamed(self) -> None:
        self.assertEqual(self.merged("A\nb\nc\nd\ne\n", "A\nb\nc\nd\ne\n"), ["src/x.py"])

    def test_an_unknown_start_head_is_a_history_violation(self) -> None:
        from foreman.history.write_scope import check_write_scope

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task("all", developer)
        stored = store.get_task(task.id)
        role = replace(self.roles["developer"], write_scope=("*.txt",))
        violation = check_write_scope(
            str(self.repo_path),
            role=role,
            step="develop",
            branch=stored.branch_name,
            default_branch="main",
            before="1" * 40,
        )
        self.assertIsNotNone(violation)
        self.assertEqual(violation.payload["kind"], "history")


class SnapshotGapTests(OrchestratorTestCase):
    """The snapshot of loose files (FOR-122): staged content, big files, nested repositories."""

    def setUp(self) -> None:
        super().setUp()
        self.repo, _ = self.create_workspace()
        self.initialize_repo(self.repo)

    def test_staging_a_different_version_changes_the_snapshot(self) -> None:
        from foreman.repo.git import uncommitted_snapshot

        self.write_text(self.repo / "a.txt", "one\n")
        self.git(self.repo, "add", "a.txt")
        first = uncommitted_snapshot(str(self.repo))
        # The worktree content is the same one the index had; only the index changes.
        self.write_text(self.repo / "a.txt", "two\n")
        self.git(self.repo, "add", "a.txt")
        self.write_text(self.repo / "a.txt", "one\n")
        second = uncommitted_snapshot(str(self.repo))
        self.assertNotEqual(first["a.txt"], second["a.txt"])

    def test_a_large_file_is_hashed_in_chunks(self) -> None:
        from foreman.repo import git as repo_git

        self.write_text(self.repo / "big.bin", "x" * 3_000_000)
        before = repo_git.uncommitted_snapshot(str(self.repo))
        self.write_text(self.repo / "big.bin", "x" * 2_999_999 + "y")
        self.assertNotEqual(before["big.bin"], repo_git.uncommitted_snapshot(str(self.repo))["big.bin"])

    def test_a_nested_repository_is_named_not_recorded_as_gone(self) -> None:
        from foreman.repo.git import is_nested_repository, uncommitted_snapshot

        nested = self.repo / "vendor/lib"
        nested.mkdir(parents=True)
        self.git(nested, "init", "-q")
        self.write_text(nested / "f.txt", "x\n")
        snapshot = uncommitted_snapshot(str(self.repo))
        self.assertEqual(list(snapshot), ["vendor/lib/"])
        self.assertTrue(is_nested_repository(snapshot["vendor/lib/"]))

    def test_a_start_without_a_snapshot_blames_no_loose_file(self) -> None:
        from foreman.history.write_scope import check_write_scope

        self.write_text(self.repo / "old.py", "left by an earlier step\n")
        role = replace(self.roles["developer"], write_scope=("*.txt",))
        found = check_write_scope(
            str(self.repo), role=role, step="develop", branch="main", default_branch="main",
            before=None, worktree_path=str(self.repo), dirty_before=None,
        )
        self.assertIsNone(found)
        # With a snapshot, a new file is blamed.
        found = check_write_scope(
            str(self.repo), role=role, step="develop", branch="main", default_branch="main",
            before=None, worktree_path=str(self.repo), dirty_before={},
        )
        self.assertIn("old.py", found.reason)
