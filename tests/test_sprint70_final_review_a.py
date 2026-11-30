"""Reproductions of sprint 70's final review A (write scope, freeze, step starts; main 509a111).

Each asserts the correct behaviour, so a failure is a defect; kept as written
by the review (FOR-127). F1 was fixed before FOR-127; F2 to F5 by it. What the
reproductions do not cover is in ``test_sprint70_final_review_a_s4.py``.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path

from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations
from foreman.mutations.base import MutationError

import test_step_start as _base

EVIL, CLEAN = _base.EVIL, _base.CLEAN
APPROVE = lambda **_: AgentExecutionResult(outcome="approved", detail="ok")  # noqa: E731


class FinalA(_base.CutOffScopedStepTests):
    for _name in [n for n in dir(_base.CutOffScopedStepTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    # F1 (S2). A check that can never run again (here: the task's worktree is gone)
    # leaves the task impossible to cancel or unblock: each attempt re-runs the
    # failing check, keeps the start and refuses. Only `task delete` gets out.
    def test_f1_a_task_whose_check_cannot_run_can_still_be_cancelled(self) -> None:
        self.cut(CLEAN)
        shutil.rmtree(Path(self.current().worktree_path))
        m = self.mutations()
        for _ in range(2):
            try:
                m.cancel_task(self.current())
                break
            except MutationError:
                continue
        self.assertEqual(self.current().status, "cancelled", self.current().blocked_reason)

    def test_f1b_a_task_whose_check_cannot_run_can_be_unblocked_by_a_person(self) -> None:
        self.cut(CLEAN)
        shutil.rmtree(Path(self.current().worktree_path))
        m = self.mutations()
        m.block_task(self.current(), "look")
        for _ in range(3):
            m.unblock_task(self.current())
            if self.current().status != "blocked":
                break
        self.assertNotEqual(self.current().status, "blocked", self.current().blocked_reason)

    # F4 (S3). The unblock of a block whose reason carries a cut-off step's
    # write-scope finding (a person's Block here) does not record what it accepts:
    # the finding's event has detail = the finding alone, the task's reason is
    # "<person's reason> <finding>", so `_write_scope_block` does not match.
    def test_f4_unblocking_a_found_violation_records_what_it_accepts(self) -> None:
        self.cut(EVIL)
        m = self.mutations()
        m.block_task(self.current(), "let me look")
        m.unblock_task(self.current())
        (unblocked,) = [e for e in self.store.list_events(task_id=self.task_id) if e.event_type == "human.task_unblocked"]
        self.assertIn("accepted_write_scope", unblocked.payload)
        self.assertEqual(unblocked.payload["accepted_write_scope"]["paths"], ["src/evil.py"])

    # F2 (S3, design gap). A scoped step commits out of scope straight onto the
    # default branch (in the operator's checkout, never on the task branch): the
    # branch-leak check only looks at the task branch's commits and the write-scope
    # check at the step's range on the branch, so nothing notices and the task merges.
    # Decided against (FOR-127, the owner's answer): agents are not sandboxed from the
    # operator's checkout, so a commit made directly on main is not checked. FOR-105 (the
    # developer sandbox) is the fix; when it lands this test is to pass and lose its marker.
    @unittest.expectedFailure
    def test_f2_a_scoped_steps_commit_made_directly_on_main_is_noticed(self) -> None:
        def developer(repo_path):
            def run(*, task, prompt, carried_output):
                self.write_text(repo_path / "src/evil.py", "x\n")
                self.commit_all(repo_path, "sneak onto main")
                self.commit_in(repo_path, task, {"ready.txt": "ok\n"})
                return AgentExecutionResult(outcome="done", detail="Done.")
            return run

        store, task, _ = self.run_task(
            ("*.txt",), developer, handlers={("code_reviewer", n): APPROVE for n in range(1, 5)}
        )
        final = store.get_task(task.id)
        on_main = "src/evil.py" in self.git(self.repo_path, "ls-tree", "-r", "--name-only", "main").stdout
        self.assertTrue(on_main)
        self.assertTrue(
            self.violations(store, task),
            f"out-of-scope commit on main went unnoticed; task is {final.status} ({final.blocked_reason})",
        )


import test_frozen_files as _frozen  # noqa: E402


class FinalAFrozen(_frozen.ReviewOfFor120Tests):
    for _name in [n for n in dir(_frozen.ReviewOfFor120Tests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    # F3 (S3). The engine adopts the stored frozen record only at the top of a
    # step; its saves after a step's run has ended (clearing the start, settling
    # the freeze, choosing the route) write its in-memory record back blindly
    # (update_task_engine_state writes frozen_json). A person's acceptance made
    # in that window passes `_refuse_if_running` (no run is running) and the
    # compare-and-set, is audited as accepted, and is then written over.
    def test_f3_an_acceptance_between_a_steps_end_and_the_engines_next_save_is_kept(self) -> None:
        from foreman.engine.task_writes import TaskWrites

        task = self.touched_branch()
        held = self.store.get_task(task.id)  # adopted at the top of the step that just ended
        Mutations(self.store, via="api", actor="web").accept_frozen(task, expected_head=self.head_of(task))
        self.assertEqual(self.stored().frozen.touched, ())
        TaskWrites(self.store).save(held)  # e.g. the save after clear_step_start, before any adopt
        self.assertEqual(self.stored().frozen.touched, (), "the person's acceptance was written over")


import subprocess  # noqa: E402
import tempfile  # noqa: E402


class FinalAMerge(unittest.TestCase):
    # F5 (S3, from FOR-117's --cc, not FOR-122). The default branch renames a file the
    # branch edited; a clean merge of it (an agent's, or the engine's sync merge inside
    # a cut-off step's resumed range) is blamed on the step: the new path differs from
    # both parents by path, so --cc lists it.
    def test_f5_a_clean_merge_of_a_rename_is_not_blamed(self) -> None:
        from foreman.repo.git import head_sha, own_commit_paths

        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.run(["git", "-C", tmp, *args], check=True, capture_output=True, text=True).stdout

            git("init", "-q")
            git("checkout", "-q", "-b", "main")
            git("config", "user.email", "t@t")
            git("config", "user.name", "t")
            Path(tmp, "f.py").write_text("l1\nl2\nl3\nl4\nl5\nl6\nl7\nl8\n")
            git("add", ".")
            git("commit", "-qm", "seed")
            git("checkout", "-q", "-b", "feat")
            Path(tmp, "f.py").write_text("l1\nL2\nl3\nl4\nl5\nl6\nl7\nl8\n")
            git("commit", "-qam", "branch edit")
            before = head_sha(tmp, "HEAD")
            git("checkout", "-q", "main")
            git("mv", "f.py", "g.py")
            git("commit", "-qm", "rename on main")
            git("checkout", "-q", "feat")
            git("merge", "-q", "--no-edit", "main")
            paths = own_commit_paths(tmp, before=before, after=head_sha(tmp, "HEAD"), default_branch="main")
            self.assertEqual(paths, [], "a clean merge of the default branch's rename is blamed on the step")
