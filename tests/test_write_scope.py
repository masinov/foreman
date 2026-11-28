"""A role's write scope: parsed, and a step's own commits checked against it (ADR-0041 section 5)."""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path

from foreman.definitions.roles import RoleLoadError, load_roles, load_role_text, paths_outside_scope
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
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
    def run_task(self, scope, handler, *, prepare=None, seed=None, handlers=None):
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
        ForemanOrchestrator(
            store, roles=roles, workflows=self.workflows, agent_executor=executor
        ).run_project(project.id)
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

    def test_unblocking_runs_the_step_again(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n", "src/a.py": "x\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(("*.txt",), developer)
        self.assertEqual(store.get_task(task.id).workflow_current_step, "develop")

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


if __name__ == "__main__":
    unittest.main()
