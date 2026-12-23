"""Sprint 70's final review A (FOR-127): what the reproductions do not cover.

The reproductions are in ``test_sprint70_final_review_a.py`` (F2 to F5); these
cover the other side of each fix (what is still blamed, what is still kept) and
each S4 finding.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from foreman.definitions.roles import RoleLoadError  # noqa: E402
from foreman.domain.frozen import Frozen, FrozenPin, FrozenTouch  # noqa: E402
from foreman.engine.results import AgentExecutionResult  # noqa: E402
from foreman.history.step_start import UNCHECKED_WORDS, account_for_step_start  # noqa: E402
from foreman.repo.git import head_sha, own_commit_paths, uncommitted_snapshot  # noqa: E402

import test_step_start as _base  # noqa: E402

EVIL, CLEAN = _base.EVIL, _base.CLEAN
APPROVE = lambda **_: AgentExecutionResult(outcome="approved", detail="ok")  # noqa: E731


class _Repo(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        for args in (("init", "-q"), ("checkout", "-q", "-b", "main"),
                     ("config", "user.email", "t@t"), ("config", "user.name", "t")):
            self.git(*args)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args], check=True, capture_output=True, text=True
        ).stdout

    def write(self, name: str, text: str, root: Path | None = None) -> None:
        path = (root or self.repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


LINES = "".join(f"l{n}\n" for n in range(1, 13))


class MergeAcrossARenameTests(_Repo):
    """F5: a merge's own paths follow a rename; what the merge itself did is still counted."""

    def branch_edit_and_main_rename(self, *, main_edits: bool = False) -> str:
        self.write("f.py", LINES)
        self.git("add", ".")
        self.git("commit", "-qm", "seed")
        self.git("checkout", "-q", "-b", "feat")
        self.write("f.py", LINES.replace("l2\n", "L2\n"))
        self.git("commit", "-qam", "branch edit")
        before = head_sha(self.repo, "HEAD")
        self.git("checkout", "-q", "main")
        self.git("mv", "f.py", "g.py")
        if main_edits:
            self.write("g.py", LINES.replace("l11\n", "L11\n"))
            self.git("add", ".")
        self.git("commit", "-qm", "rename on main")
        self.git("checkout", "-q", "feat")
        return before

    def paths(self, before: str) -> list[str]:
        return own_commit_paths(self.repo, before=before, after=head_sha(self.repo, "HEAD"), default_branch="main")

    def test_a_clean_merge_of_a_rename_and_an_edit_on_main_is_not_blamed(self) -> None:
        before = self.branch_edit_and_main_rename(main_edits=True)
        self.git("merge", "-q", "--no-edit", "main")
        self.assertEqual(self.paths(before), [])

    def test_an_edit_made_inside_the_merge_of_a_rename_is_blamed(self) -> None:
        before = self.branch_edit_and_main_rename()
        self.git("merge", "-q", "--no-commit", "main")
        self.write("g.py", LINES.replace("l2\n", "L2\n").replace("l7\n", "SNEAKED\n"))
        self.git("add", "g.py")
        self.git("commit", "-qm", "merge with an edit")
        self.assertEqual(self.paths(before), ["g.py"])

    def test_a_merge_of_a_rename_that_drops_the_default_branchs_edit_is_blamed(self) -> None:
        before = self.branch_edit_and_main_rename(main_edits=True)
        self.git("merge", "-q", "--no-commit", "main")
        # The branch's side only: main's L11 is reverted inside the merge.
        self.write("g.py", LINES.replace("l2\n", "L2\n"))
        self.git("add", "g.py")
        self.git("commit", "-qm", "merge dropping main's edit")
        self.assertIn("g.py", self.paths(before))


class FrozenRecordMergeTests(unittest.TestCase):
    """F3: the engine's change and a person's acceptance, both made from one record, are both kept."""

    def test_both_sides_are_kept(self) -> None:
        pin = lambda blob: FrozenPin(blob)  # noqa: E731
        base = Frozen(
            files=("a.py", "b.py"), commit="c1", step="plan",
            touched=(FrozenTouch("a.py", "develop", "h1"), FrozenTouch("b.py", "develop", "h1")),
            pins={"a.py": pin("a1"), "b.py": pin("b1")},
        )
        # A person accepted a.py at its new content.
        theirs = Frozen(
            files=base.files, commit="h1", step="plan",
            touched=(FrozenTouch("b.py", "develop", "h1"),),
            pins={"a.py": pin("a2"), "b.py": pin("b1")},
        )
        # The engine, from the same record, froze c.py and still finds both touched.
        ours = Frozen(
            files=("a.py", "b.py", "c.py"), commit="h2", step="plan",
            touched=base.touched,
            pins={"a.py": pin("a1"), "b.py": pin("b1"), "c.py": pin("c1")},
        )
        merged = ours.merged(base=base, theirs=theirs)
        self.assertEqual(merged.files, ("a.py", "b.py", "c.py"))
        self.assertEqual(merged.pins["a.py"], pin("a2"))
        self.assertEqual(merged.pins["c.py"], pin("c1"))
        self.assertEqual([t.path for t in merged.touched], ["b.py"])
        self.assertEqual(merged.commit, "h2")
        # One side unchanged: the other is taken whole.
        self.assertEqual(base.merged(base=base, theirs=theirs), theirs)
        self.assertEqual(ours.merged(base=base, theirs=base), ours)


class SnapshotTests(_Repo):
    def setUp(self) -> None:
        super().setUp()
        self.write("a.txt", "a\n")
        self.git("add", ".")
        self.git("commit", "-qm", "seed")

    def test_staging_a_loose_file_as_it_is_is_not_a_change(self) -> None:
        self.write("a.txt", "loose\n")
        before = uncommitted_snapshot(self.repo)
        self.git("add", "a.txt")
        self.assertEqual(uncommitted_snapshot(self.repo), before)

    def test_staging_another_version_than_the_worktree_holds_is_a_change(self) -> None:
        self.write("a.txt", "loose\n")
        before = uncommitted_snapshot(self.repo)
        self.write("a.txt", "staged\n")
        self.git("add", "a.txt")
        self.write("a.txt", "loose\n")
        self.assertNotEqual(uncommitted_snapshot(self.repo), before)

    def test_a_nested_repository_dirty_at_start_is_still_seen_changing(self) -> None:
        nested = self.repo / "vendor/lib"
        nested.mkdir(parents=True)
        self.git("init", "-q", cwd=nested)
        self.write("f.txt", "x\n", root=nested)
        before = uncommitted_snapshot(self.repo)
        self.assertEqual(uncommitted_snapshot(self.repo), before)
        self.write("f.txt", "changed by the step\n", root=nested)
        self.assertNotEqual(uncommitted_snapshot(self.repo)["vendor/lib/"], before["vendor/lib/"])

    def test_a_start_noted_with_the_old_nested_record_does_not_blame_it(self) -> None:
        from dataclasses import replace

        from foreman.definitions.roles import default_roles_dir, load_roles
        from foreman.history.write_scope import check_write_scope
        from foreman.repo.git import NESTED_REPOSITORY

        nested = self.repo / "vendor/lib"
        nested.mkdir(parents=True)
        self.git("init", "-q", cwd=nested)
        self.write("f.txt", "x\n", root=nested)
        role = replace(load_roles(default_roles_dir())["developer"], write_scope=("*.txt",))
        found = check_write_scope(
            str(self.repo), role=role, step="develop", branch="main", default_branch="main",
            before=head_sha(self.repo, "HEAD"), worktree_path=str(self.repo),
            dirty_before={"vendor/lib/": NESTED_REPOSITORY},
        )
        self.assertIsNone(found)


class EngineSideTests(_base.CutOffScopedStepTests):
    for _name in [n for n in dir(_base.CutOffScopedStepTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    # S4: the error block reads the project's definitions inside the check.
    def test_an_error_block_whose_definitions_do_not_load_still_blocks(self) -> None:
        self.cut(EVIL)
        self.orchestrator._definitions_given = False
        broken = mock.Mock(side_effect=RoleLoadError("role 'developer' does not load"))
        with mock.patch("foreman.history.step_start.project_definitions", broken), mock.patch(
            "foreman.engine.orchestrator.base.project_definitions", broken
        ):
            self.orchestrator.block_task_for_error(self.task_id, "The engine failed.")
        task = self.current()
        self.assertEqual(task.status, "blocked")
        self.assertTrue(task.blocked_reason.startswith("The engine failed. "))
        self.assertIn(UNCHECKED_WORDS, task.blocked_reason)
        self.assertIn("does not load", task.blocked_reason)
        self.assertEqual(task.step_start_step, "develop")

    # S4: a step that ended and was refused is not said to be cut off.
    def test_a_step_that_ended_is_not_said_to_be_cut_off(self) -> None:
        self.cut(EVIL)
        project = self.store.get_project(self.project_id)
        project.repo_path = str(self.repo_path / "missing")
        account = account_for_step_start(
            self.store, project, self.current(),
            roles=self.orchestrator.roles, workflows=self.workflows, step_ended=True,
        )
        self.assertIn("'develop' ended and was refused and its range could not be checked", account.reason)
        self.assertNotIn("cut off", account.reason)
        cut = account_for_step_start(
            self.store, project, self.current(), roles=self.orchestrator.roles, workflows=self.workflows
        )
        self.assertIn("'develop' was cut off and", cut.reason)

    # S4: a waiting Block with no start to check writes nothing.
    def test_settling_a_waiting_block_without_a_start_saves_nothing(self) -> None:
        self.cut(CLEAN)
        task = self.current()
        task.clear_step_start()
        self.store.update_task_engine_state(task)
        self.store.request_task_block(self.task_id, reason="hold on")
        with mock.patch.object(self.store, "save_task", wraps=self.store.save_task) as saved, mock.patch.object(
            self.store, "update_task_engine_state", wraps=self.store.update_task_engine_state
        ) as engine_saved, mock.patch.object(
            self.store, "write_step_start", wraps=self.store.write_step_start
        ) as start_saved:
            self.mutations().settle_requested_block(self.current())
        saved.assert_not_called()
        engine_saved.assert_not_called()
        start_saved.assert_not_called()
        self.assertEqual(self.current().block_requested, "hold on")

    # S4: the merge lands the head its guard judged, not one read again after.
    def test_the_merge_lands_the_head_the_guard_judged(self) -> None:
        from foreman.engine.builtins.merge import MergeStep

        original = MergeStep._guard_frozen
        moved: list[str] = []

        def guard_then_move(builtin, *, project, task, store, merge_commit=None):
            refused = original(builtin, project=project, task=task, store=store, merge_commit=merge_commit)
            if not moved:
                moved.append(merge_commit or "")
                tree = self.work_dir(task, self.repo_path)
                self.write_text(tree / "late.txt", "nobody judged this\n")
                self.commit_all(tree, "a commit after the guard")
            return refused

        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        from foreman.engine.workflow_runner.builtin_steps import BuiltinSteps

        # No gate approved a commit: the merge reads the branch head itself.
        with mock.patch.object(MergeStep, "_guard_frozen", guard_then_move), mock.patch.object(
            BuiltinSteps, "_approved_commit", lambda *a, **k: None
        ):
            store, task, _ = self.run_task(
                ("*.txt",), developer, handlers={("code_reviewer", n): APPROVE for n in range(1, 5)}
            )
        self.assertTrue(moved and moved[0], "the guard judged a head")
        merges = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"]
        self.assertEqual(len(merges), 2)
        first_merge = merges[0].payload["sha"]
        first_tree = self.git(self.repo_path, "ls-tree", "-r", "--name-only", first_merge).stdout
        self.assertIn("ready.txt", first_tree)
        self.assertNotIn("late.txt", first_tree)
        first_parents = self.git(
            self.repo_path, "rev-list", "--parents", "-n", "1", first_merge
        ).stdout.split()
        self.assertEqual(first_parents[-1], moved[0])
        retests = [
            e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge_retest"
        ]
        self.assertEqual(len(retests), 1)
        self.assertEqual(retests[0].payload["reason"], "branch_moved_during_merge")
        on_main = self.git(self.repo_path, "ls-tree", "-r", "--name-only", "main").stdout
        self.assertIn("ready.txt", on_main)
        self.assertIn("late.txt", on_main)
        self.assertEqual(store.get_task(task.id).status, "done")


if __name__ == "__main__":
    unittest.main()
