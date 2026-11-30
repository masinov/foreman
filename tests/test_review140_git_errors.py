"""FOR-140 review (FOR-144): a git error loses no acceptance at Unblock and skips no planner check."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

import foreman.repo.git as git_mod
import test_planner_review128 as rev
from foreman.domain.frozen import Frozen, FrozenTouch
from foreman.engine.plan import PLAN_EVENT, plan_problems
from foreman.engine.results import AgentExecutionResult
from foreman.history.write_scope import branch_head
from foreman.repo.frozen import pin_files
from foreman.repo.git import GitError, run_git
from foreman.runner.process import EngineShutdown

TEST_FILE, FIRST, plan = rev.TEST_FILE, rev.FIRST, rev.plan
OTHER = "tests/test_b.py"
OWNER = "def test_owner():\n    assert 1 == 1\n"
WEAK = "def test_blank():\n    assert True\n"


def merge_bases(repo, base, ref):
    """Here, so that the file also loads on the merge's first parent."""

    return run_git(repo, "merge-base", "--all", base, ref).stdout.split()


def approve(**_):
    return AgentExecutionResult(outcome="approve", detail="ok")


class _Cap(rev._Planned):
    def _accept(self, paths=None):
        task = self.now()
        self.m().accept_frozen(task, expected_head=branch_head(str(self.repo_path), task.branch_name), paths=paths)

    def events(self, kind):
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == kind]

    def settle_killed(self):
        for run in self.store.list_runs(task_id=self.task.id, status="running"):
            run.status = "killed"  # what the native runner does on a stop
            self.store.save_run(run)

    def handlers(self, files=(TEST_FILE,)):
        n = iter(range(2, 90))

        def planned(*, task, prompt, carried_output):
            self.commit(task, {f: FIRST for f in files})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)])})

        def restores(*, task, prompt, carried_output):
            self.commit(task, {f: FIRST for f in files})
            return self.replans(decision="Restored.")()

        def touches(*, task, prompt, carried_output):
            self.commit(task, {f: f"def test_blank():\n    assert {next(n)}\n" for f in files})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        return {("planner", 1): planned, ("planner", 2): restores, ("planner", 3): restores,
                ("developer", 1): touches, ("developer", 2): touches, ("developer", 3): touches}

    def capped(self, files=(TEST_FILE,)):
        self.run_engine(self.handlers(files))
        task = self.now()
        self.assertEqual((task.status, task.workflow_current_step), ("blocked", "plan"))
        return task





class CapTests(_Cap):
    def test_an_unchecked_start_accepted_is_recorded_when_git_keeps_the_task_blocked(self):
        """The rule: a step start is dropped unchecked only where a person accepts
        it, and that is recorded. Here it is dropped and nothing is recorded."""

        handlers = self.handlers()

        def cut(*, task, prompt, carried_output):
            raise EngineShutdown("SIGTERM")

        handlers[("planner", 3)] = cut
        with self.assertRaises(EngineShutdown):
            self.run_engine(handlers)
        self.settle_killed()
        broken = mock.patch("foreman.history.step_start.check_write_scope", side_effect=GitError("cannot lock"))
        with broken:
            self.run_engine({})
        capped = self.now()
        self.assertEqual((capped.status, capped.workflow_current_step), ("blocked", "plan"))
        self.assertIn("could not be checked", capped.blocked_reason)
        self.assertEqual(capped.step_start_step, "plan")
        self._accept()
        with broken, mock.patch("foreman.mutations.tasks.judge_touched", side_effect=GitError("cannot lock")):
            self.m().unblock_task(self.now())
        self.assertEqual(self.now().status, "blocked", "git could not say: nothing is used up")
        self.assertEqual(self.now().step_start_step, "plan", "the start is kept")
        self.assertEqual([e for e in self.store.list_events(task_id=self.task.id)
                          if e.payload.get("accepted_unchecked")], [])
        with mock.patch("foreman.history.step_start.check_write_scope",
                        wraps=__import__("foreman.history.step_start", fromlist=["x"]).check_write_scope) as ran:
            self.m().unblock_task(self.now())  # git answers again: the range is checked now
        self.assertNotEqual(self.now().status, "blocked")
        recorded = [e for e in self.store.list_events(task_id=self.task.id) if e.payload.get("accepted_unchecked")]
        checked = ran.called
        self.assertTrue(recorded or checked,
                        "the start was dropped: never checked, and no event says a person accepted it unchecked")

    def test_a_write_scope_acceptance_is_recorded_after_a_git_error(self):
        """The same early return, after the cap's accounting found a commit outside
        the planner's scope: the later unblock no longer records accepting it."""

        handlers = self.handlers()

        def outside_then_cut(*, task, prompt, carried_output):
            self.commit(task, {"src/product.py": "x = 1\n"})
            raise EngineShutdown("SIGTERM")

        handlers[("planner", 3)] = outside_then_cut
        with self.assertRaises(EngineShutdown):
            self.run_engine(handlers)
        self.settle_killed()
        self.run_engine({})
        self.assertIn("src/product.py", self.now().blocked_reason)
        self._accept()
        with mock.patch("foreman.mutations.tasks.judge_touched", side_effect=GitError("cannot lock")):
            self.m().unblock_task(self.now())
        if self.now().status == "blocked":
            self.m().unblock_task(self.now())
        self.assertNotEqual(self.now().status, "blocked")
        self.assertTrue([e for e in self.events("human.task_unblocked") if e.payload.get("accepted_write_scope")])


class _Git(rev._Planned):
    BRANCH = "feat/plan"

    def setUp(self):
        super().setUp()
        self.task.branch_name, self.task.worktree_path = self.BRANCH, None
        run_git(self.repo_path, "checkout", "-q", "-b", self.BRANCH)

    def head(self, ref="HEAD"):
        return run_git(self.repo_path, "rev-parse", ref).stdout

    def on(self, branch, new=False, at=None):
        run_git(self.repo_path, "checkout", "-q", *(["-b"] if new else []), branch, *([at] if at else []))

    def write(self, files, message="c"):
        for name, text in files.items():
            self.write_text(self.repo_path / name, text)
        self.commit_all(self.repo_path, message)
        return self.head()

    def merge(self, ref, resolve=None):
        result = run_git(self.repo_path, "merge", "--no-ff", "--no-edit", ref, check=False)
        if result.returncode != 0:
            for name, text in (resolve or {}).items():
                self.write_text(self.repo_path / name, text)
            self.commit_all(self.repo_path, f"merge {ref}")
        return self.head()

    def freeze(self, at, touched_at=None):
        pins = pin_files(str(self.repo_path), self.task, [TEST_FILE], ref=at, default_branch="main")
        touches = (FrozenTouch(TEST_FILE, "develop", touched_at),) if touched_at else ()
        self.task.frozen = Frozen((TEST_FILE,), at, "plan", touches, pins)

    def problems(self, before, after, **fields):
        return plan_problems(str(self.repo_path), self.task, plan([("A", True)], **fields),
                             before=before, after=after, default_branch="main")


class PlannerFileTests(_Git):
    def test_a_git_failure_does_not_let_a_shared_file_through(self):
        """A failing `git merge-base` drops every file check: the plan passes."""

        self.on("main")
        self.write({"tests/test_main.py": OWNER})
        self.on(self.BRANCH)
        before = self.merge("main")
        after = self.write({"tests/test_main.py": FIRST})
        self.assertNotEqual(self.problems(before, after, how="tests/test_main.py::t"), [])
        real = git_mod.run_git

        def failing(repo, *args, check=True):
            if args[0] == "merge-base":
                return git_mod.GitCommandResult(args=args, returncode=128, stdout="", stderr="fatal: busy")
            return real(repo, *args, check=check)

        with mock.patch("foreman.repo.git.run_git", side_effect=failing):
            self.assertNotEqual(self.problems(before, after, how="tests/test_main.py::t"), [],
                                "the plan is accepted unchecked, and main's test is overwritten and frozen")



GIT_READS_AT_A_CAP = ("foreman.mutations.tasks.judge_touched", "foreman.history.capped.resolve_route")


class UnblockAtACapTests(_Cap):
    """An error at each git read of the decision leaves everything as it was (FOR-144)."""

    def _blocked(self, kind):
        handlers = self.handlers()

        def commits_outside_then_cut(*, task, prompt, carried_output):
            self.commit(task, {"src/product.py": "x = 1\n"})
            raise EngineShutdown("SIGTERM")

        def cut(*, task, prompt, carried_output):
            raise EngineShutdown("SIGTERM")

        handlers[("planner", 3)] = commits_outside_then_cut if kind == "violation" else cut
        broken = mock.patch("foreman.history.step_start.check_write_scope", side_effect=GitError("cannot lock"))
        with self.assertRaises(EngineShutdown):
            self.run_engine(handlers)
        self.settle_killed()
        if kind == "unchecked":
            with broken:
                self.run_engine({})
        else:
            self.run_engine({})
        self.assertEqual(self.now().status, "blocked")
        self._accept()
        return broken if kind == "unchecked" else mock.patch("builtins.id", id)

    def _state(self):
        task = self.now()
        return (task.status, task.workflow_current_step, task.step_start_step, task.step_start_head,
                dict(task.step_visit_counts), [e.id for e in self.store.list_events(task_id=self.task.id)])

    def _each(self, kind):
        for read in GIT_READS_AT_A_CAP:
            with self.subTest(kind=kind, read=read):
                self.setUp()
                try:
                    around = self._blocked(kind)
                    before = self._state()
                    reason = self.now().blocked_reason
                    with around, mock.patch(read, side_effect=GitError("cannot lock")):
                        self.m().unblock_task(self.now())
                    after = self._state()
                    self.assertEqual(after, before)
                    self.assertTrue(self.now().blocked_reason.startswith(reason))
                    self.m().unblock_task(self.now())  # git answers again
                    self.assertEqual(self.now().status, "todo")
                    unblocks = self.events("human.task_unblocked")
                    scope = [e for e in unblocks if e.payload.get("accepted_write_scope")]
                    self.assertEqual(len(scope), 1 if kind == "violation" else 0)
                    resumed = [e for e in unblocks if e.payload.get("resumed_after")]
                    self.assertEqual(len(resumed), 1)
                finally:
                    self.tearDown()

    def test_a_clean_block_keeps_everything_when_git_fails_each_read(self):
        self._each("neither")

    def test_a_write_scope_block_keeps_its_acceptance_when_git_fails_each_read(self):
        self._each("violation")

    def test_an_unchecked_start_keeps_its_start_when_git_fails_each_read(self):
        self._each("unchecked")

    def test_a_write_scope_block_whose_reason_has_words_added_is_still_recorded(self):
        self._blocked("violation")
        task = self.now()
        task.blocked_reason = f"{task.blocked_reason} Some words added later."
        self.store.save_task(task)
        self.m().unblock_task(self.now())
        recorded = [e for e in self.events("human.task_unblocked") if e.payload.get("accepted_write_scope")]
        self.assertEqual(len(recorded), 1)


class PlanChecksGitErrorTests(_Cap):
    READS = ("merge_bases", "own_commit_changes", "tree_entry_at")

    def test_an_error_at_each_git_read_applies_and_freezes_nothing_then_a_later_run_applies(self):
        for read in self.READS:
            with self.subTest(read=read):
                self.setUp()
                try:
                    with mock.patch(f"foreman.engine.plan.{read}", side_effect=GitError("cannot lock")):
                        self.run_engine({("planner", 1): self.handlers()[("planner", 1)]})
                    task = self.now()
                    self.assertEqual((task.status, task.workflow_current_step), ("blocked", "plan"))
                    self.assertIn("git could not check", task.blocked_reason)
                    self.assertEqual(self.events(PLAN_EVENT), [])
                    self.assertFalse(task.frozen)
                    self.assertFalse(task.acceptance_criteria)
                    self.m().unblock_task(self.now())
                    again = self.handlers()

                    def planned_again(*, task, prompt, carried_output):
                        self.commit(task, {TEST_FILE: FIRST + "# again\n"})
                        return AgentExecutionResult(outcome="done", detail="Planned.", record={
                            "kind": "plan", "fields": plan([("A blank title is refused", True)])})

                    again[("planner", 1)] = again[("planner", 2)] = planned_again
                    self.run_engine(again)
                    self.assertTrue(self.events(PLAN_EVENT))
                    self.assertTrue(self.now().acceptance_criteria)
                finally:
                    self.tearDown()
