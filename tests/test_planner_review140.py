"""FOR-140: the planner at its cap, main's files, and the files a planner is shown.

The FOR-128 review's reproductions are kept in ``test_planner_review128.py``;
these cover the rest of FOR-140's acceptance criteria:

1. Unblock at a step's cap, through the engine, in every case the task names.
2. A planner's own files against what the branch took from the default branch.
3. Every touched file in the planner's prompt, each with some of its diff.
4. Earlier answers bounded as a section, an answer still needed whole.
6. What undoing a piece of FOR-128 breaks.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

import test_planner_review128 as rev  # noqa: E402
from foreman.definitions.layers import project_definitions, save_role, save_workflow  # noqa: E402
from foreman.definitions.question import (  # noqa: E402
    MAX_EARLIER_SECTION_CHARS,
    WHOLE_TEXT_WHERE,
    earlier_answers_section,
)
from foreman.definitions.roles import default_roles_dir  # noqa: E402
from foreman.definitions.workflows import default_workflows_dir  # noqa: E402
from foreman.domain.frozen import Frozen, FrozenTouch  # noqa: E402
from foreman.engine.orchestrator import ForemanOrchestrator  # noqa: E402
from foreman.engine.plan import plan_problems  # noqa: E402
from foreman.engine.results import AgentExecutionResult  # noqa: E402
from foreman.history.capped import STEP_CAP_EVENT  # noqa: E402
from foreman.history.plans import PLAN_EVENT  # noqa: E402
from foreman.history.write_scope import branch_head  # noqa: E402
from foreman.mutations import Mutations  # noqa: E402
from foreman.repo.frozen import pin_files  # noqa: E402
from foreman.repo.git import GitError, merge_bases, run_git  # noqa: E402
from foreman.runner.process import EngineShutdown  # noqa: E402
from foreman.store import ForemanStore  # noqa: E402

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor  # noqa: E402

TEST_FILE = rev.TEST_FILE
FIRST = rev.FIRST
OTHER = "tests/test_b.py"
OWNER = "def test_owner():\n    assert 1 == 1\n"
plan = rev.plan


def approve(**_):
    return AgentExecutionResult(outcome="approve", detail="ok")


# ── 1. Unblock at a cap ───────────────────────────────────────────────────────


class CapUnblockTests(rev._Planned):
    """Unblocking a task its planner's cap blocked, through the engine."""

    def _capped(self, files=(TEST_FILE,)):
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

        self.run_engine({("planner", 1): planned, ("planner", 2): restores, ("planner", 3): restores,
                         ("developer", 1): touches, ("developer", 2): touches, ("developer", 3): touches})
        capped = self.now()
        self.assertEqual(capped.status, "blocked")
        self.assertEqual(capped.workflow_current_step, "plan")
        return capped

    def _accept(self, paths=None):
        task = self.now()
        self.m().accept_frozen(task, expected_head=branch_head(str(self.repo_path), task.branch_name), paths=paths)

    def _cap_events(self):
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == STEP_CAP_EVENT]

    def _runs_the_plan_step_once_more(self):
        after = self.now()
        self.assertEqual(after.status, "todo")
        self.assertEqual(after.workflow_current_step, "plan")
        self.assertEqual(after.step_visit_counts.get("plan"), 2)
        self.assertNotIn("A person accepted", after.workflow_carried_output or "")

    def test_no_file_touched_runs_the_step_once_more_with_its_text(self):
        capped = rev.CapNothingAccepted._review_loops_to_plan(self)
        self.assertEqual(self._cap_events()[-1].payload["touched"], [])
        self.assertIn("Unblock runs the step once more", capped.blocked_reason)
        self.assertNotIn("Accept the change", capped.blocked_reason)
        self.m().unblock_task(capped)
        self._runs_the_plan_step_once_more()
        self.assertIn("THE REVIEW SAYS", self.now().workflow_carried_output)

    def test_every_touched_file_accepted_goes_on_and_says_so(self):
        capped = self._capped(files=(TEST_FILE, OTHER))
        self.assertEqual(sorted(self._cap_events()[-1].payload["touched"]), sorted([TEST_FILE, OTHER]))
        self.assertIn("Frozen files changed since they were frozen:", capped.blocked_reason)
        self.assertIn(TEST_FILE, capped.blocked_reason)
        self.assertIn(OTHER, capped.blocked_reason)
        self._accept()
        self.m().unblock_task(self.now())
        after = self.now()
        self.assertEqual(after.workflow_current_step, "develop")
        self.assertEqual(after.step_visit_counts.get("plan"), 3)
        self.assertIn("A person accepted the change to the frozen files", after.workflow_carried_output)
        self.assertIn(TEST_FILE, after.workflow_carried_output)
        self.assertIn(OTHER, after.workflow_carried_output)
        unblocked = [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == "human.task_unblocked"]
        self.assertEqual(unblocked[-1].payload["resumed_after"]["to_step"], "develop")
        self.assertEqual(sorted(unblocked[-1].payload["resumed_after"]["accepted"]), sorted([TEST_FILE, OTHER]))
        executor = self.run_engine({("developer", 1): self.developed(8), ("code_reviewer", 1): approve})
        self.assertIsNone(executor.call_counts.get("planner"))
        self.assertEqual(executor.call_counts.get("developer"), 1)

    def test_only_some_files_accepted_runs_the_planner_once_more(self):
        self._capped(files=(TEST_FILE, OTHER))
        self._accept([TEST_FILE])
        self.m().unblock_task(self.now())
        self._runs_the_plan_step_once_more()
        executor = self.run_engine({("planner", 1): self.replans(accept=[OTHER], decision="ok"),
                                    ("developer", 1): self.developed(9), ("code_reviewer", 1): approve})
        self.assertEqual(executor.call_counts.get("planner"), 1)

    def test_content_changed_after_the_acceptance_runs_the_planner(self):
        self._capped()
        self._accept()
        self.commit(self.now(), {TEST_FILE: "def test_blank():\n    pass\n"})
        self.m().unblock_task(self.now())
        self._runs_the_plan_step_once_more()

    def test_a_file_restored_by_hand_runs_the_planner_and_nobody_is_said_to_have_accepted(self):
        self._capped()
        self.commit(self.now(), {TEST_FILE: FIRST})
        self.m().unblock_task(self.now())
        self._runs_the_plan_step_once_more()

    def test_an_acceptance_from_before_the_block_does_not_count(self):
        self._capped()
        self._accept()
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().workflow_current_step, "develop")

        def touches(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: "def test_blank():\n    assert 'again'\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_engine({("developer", 1): touches})
        self.assertEqual(len(self._cap_events()), 2)
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().workflow_current_step, "plan")

    def test_a_planner_that_never_applied_a_plan_runs_again_though_the_change_is_accepted(self):
        cut_off_three_times(self)
        self.run_engine({})  # capped; the cut-off step is accounted
        self.m().unblock_task(self.now())
        # Its unfinished check frozen, though no plan was ever applied, and a
        # person's edit of it; the step at its cap again.
        task = self.now()
        head = branch_head(str(self.repo_path), task.branch_name)
        frozen = Frozen((TEST_FILE,), head, "plan", (), pin_files(
            str(self.repo_path), task, [TEST_FILE], ref=head, default_branch="main"))
        self.assertTrue(self.store.replace_frozen(task.id, expected=self.store.frozen_record(task.id), frozen=frozen))
        task = self.now()
        task.step_visit_counts = {**task.step_visit_counts, "plan": 3}
        self.store.save_task(task)
        tree = self.work_dir(task, self.repo_path)
        frozen_file = TEST_FILE
        self.write_text(tree / frozen_file, "def test_blank():\n    assert 'a person'\n")
        self.commit_all(tree, "a person edits the check")
        self.run_engine({})
        capped = self.now()
        self.assertEqual(capped.status, "blocked")
        self.assertEqual(self._cap_events()[-1].payload["touched"], [frozen_file])
        self.assertIn("No plan has been applied yet", capped.blocked_reason)
        self.assertNotIn("go on to step", capped.blocked_reason)
        self._accept()
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().workflow_current_step, "plan")

    def test_a_git_error_keeps_the_block_and_the_acceptance_and_a_later_unblock_goes_on(self):
        self._capped()
        self._accept()
        pins = dict(self.now().frozen.pins)
        with mock.patch("foreman.mutations.tasks.judge_touched", side_effect=GitError("index.lock")):
            self.m().unblock_task(self.now())
        kept = self.now()
        self.assertEqual(kept.status, "blocked")
        self.assertEqual(kept.workflow_current_step, "plan")
        self.assertIn("index.lock", kept.blocked_reason)
        self.assertIn("the acceptance is kept", kept.blocked_reason)
        self.assertEqual(dict(kept.frozen.pins), pins)
        self.m().unblock_task(kept)
        self.assertEqual(self.now().workflow_current_step, "develop")

    def test_a_git_error_choosing_the_route_keeps_the_block(self):
        self._capped()
        self._accept()
        with mock.patch("foreman.history.capped.resolve_route", side_effect=GitError("busy")):
            self.m().unblock_task(self.now())
        self.assertEqual(self.now().status, "blocked")
        self.assertIn("busy", self.now().blocked_reason)

    def test_an_older_cap_event_without_the_list_counts_as_empty(self):
        self._capped()
        cap = self._cap_events()[-1]
        payload = {k: v for k, v in cap.payload.items() if k != "touched"}
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE events SET payload_json = ? WHERE id = ?", (json.dumps(payload), cap.id))
        self._accept()
        self.m().unblock_task(self.now())
        self._runs_the_plan_step_once_more()

    def test_reset_visits_runs_the_planner_with_every_count_reset(self):
        self._capped()
        self._accept()
        self.m().unblock_task(self.now(), reset_visits=True)
        after = self.now()
        self.assertEqual(after.workflow_current_step, "plan")
        self.assertEqual(after.step_visit_counts, {})

    def test_a_capped_step_that_freezes_nothing_runs_once_more_whatever_is_accepted(self):
        self.use_workflow(lambda t: t.replace(
            'id = "develop"\nrole = "developer"', 'id = "develop"\nrole = "developer"\nmax_visits = 2'))
        handlers = {("planner", 1): self.planned}
        for n in (1, 2):
            handlers[("developer", n)] = self.developed(n)
            handlers[("code_reviewer", n)] = self.deny
        self.run_engine(handlers)
        capped = self.now()
        self.assertEqual((capped.status, capped.workflow_current_step), ("blocked", "develop"))
        self.commit(capped, {TEST_FILE: "def test_blank():\n    assert 'a person'\n"})
        self._accept()
        self.assertEqual(self._cap_events()[-1].payload["touched"], [])
        self.assertIn("Unblock runs the step once more", capped.blocked_reason)
        self.m().unblock_task(self.now())
        after = self.now()
        self.assertEqual(after.workflow_current_step, "develop")
        self.assertIn("THE REVIEW SAYS", after.workflow_carried_output or "")


def cut_off_three_times(case):
    """The shipped workflow's planner stopped three times while it works, then capped."""

    def cut_off(n):
        def handler(*, task, prompt, carried_output):
            if n == 1:
                case.commit(task, {TEST_FILE: FIRST})
            raise EngineShutdown("SIGTERM")
        return handler

    for n in (1, 2, 3):
        with case.assertRaises(EngineShutdown):
            case.run_engine({("planner", 1): cut_off(n)})
        for run in case.store.list_runs(task_id=case.task.id, status="running"):
            run.status = "killed"  # what the native runner does on a stop
            case.store.save_run(run)


class CutOffPlannerTests(rev._Planned):
    def test_the_capped_cut_off_planner_runs_again_and_the_task_needs_a_plan(self):
        cut_off_three_times(self)
        self.run_engine({})
        self.assertEqual(self.now().status, "blocked")
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().workflow_current_step, "plan")

        # Cut off once more: capped again, never done, still no criteria.
        with self.assertRaises(EngineShutdown):
            self.run_engine({("planner", 1): lambda **_: (_ for _ in ()).throw(EngineShutdown("SIGTERM"))})
        for run in self.store.list_runs(task_id=self.task.id, status="running"):
            run.status = "killed"
            self.store.save_run(run)
        self.run_engine({("developer", 1): self.developed()})
        stuck = self.now()
        self.assertEqual((stuck.status, stuck.workflow_current_step), ("blocked", "plan"))
        self.assertIsNone(stuck.acceptance_criteria)
        self.assertFalse([e for e in self.store.list_events(task_id=self.task.id) if e.event_type == PLAN_EVENT])

        self.m().unblock_task(stuck)

        def plans(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: FIRST + "\n\ndef test_long():\n    assert False\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)])})

        executor = self.run_engine({("planner", 1): plans, ("developer", 1): self.developed(),
                                    ("code_reviewer", 1): approve})
        planned = self.now()
        self.assertEqual(executor.call_counts.get("planner"), 1)
        self.assertIn("A blank title is refused", planned.acceptance_criteria)
        self.assertTrue([e for e in self.store.list_events(task_id=self.task.id) if e.event_type == PLAN_EVENT])
        self.assertEqual(executor.call_counts.get("developer"), 1)


# ── 2. The planner's own files ────────────────────────────────────────────────


class PlannerFilesTests(rev._Planned):
    """What a planner may change, against what the branch took from the default branch."""

    BRANCH = "feat/plan"

    def setUp(self):
        super().setUp()
        self.task.branch_name = self.BRANCH
        self.task.worktree_path = None

    def head(self, ref="HEAD"):
        return run_git(self.repo_path, "rev-parse", ref).stdout.strip()

    def on(self, branch):
        run_git(self.repo_path, "checkout", "-q", branch)

    def write(self, files, message="c"):
        for name, text in files.items():
            self.write_text(self.repo_path / name, text)
        self.commit_all(self.repo_path, message)
        return self.head()

    def merge_main(self, resolve=None):
        result = run_git(self.repo_path, "merge", "--no-edit", "main", check=False)
        if result.returncode != 0:
            for name, text in (resolve or {}).items():
                self.write_text(self.repo_path / name, text)
            self.commit_all(self.repo_path, "merge main")
        return self.head()

    def freeze(self, at, touched=True):
        pins = pin_files(str(self.repo_path), self.task, [TEST_FILE], ref=at, default_branch="main")
        touches = (FrozenTouch(TEST_FILE, "develop", at),) if touched else ()
        self.task.frozen = Frozen((TEST_FILE,), at, "plan", touches, pins)

    def problems(self, before, after, **fields):
        return plan_problems(str(self.repo_path), self.task, plan([("A", True)], **fields),
                             before=before, after=after, default_branch="main")

    def frozen_branch(self):
        """The branch with the planner's frozen check, and the developer's change to it."""

        run_git(self.repo_path, "checkout", "-q", "-b", self.BRANCH)
        frozen_at = self.write({TEST_FILE: FIRST}, "test: the planner's check")
        self.freeze(frozen_at, touched=False)
        self.write({TEST_FILE: "def test_blank():\n    assert True\n"}, "the developer weakens it")
        self.task.frozen = Frozen(self.task.frozen.files, frozen_at, "plan",
                                  (FrozenTouch(TEST_FILE, "develop", self.head()),), self.task.frozen.pins)

    @staticmethod
    def overwrote(problems):
        return any("which the default branch has added or changed since it was frozen" in p
                   and TEST_FILE in p for p in problems)

    @staticmethod
    def shared(problems, path):
        return any("existed before this task" in p and path in p for p in problems)

    # A file main added, not frozen.

    def test_main_added_it_before_the_step_and_the_branch_took_it(self):
        run_git(self.repo_path, "checkout", "-q", "-b", self.BRANCH)
        self.write({"src/a.py": "x\n"})
        self.on("main")
        self.write({"tests/test_main.py": OWNER})
        self.on(self.BRANCH)
        before = self.merge_main()
        after = self.write({"tests/test_main.py": FIRST})
        self.assertTrue(self.shared(self.problems(before, after, how="tests/test_main.py::t"), "tests/test_main.py"))
        # Restored to main's content in a later commit, it is still not the planner's.
        restored = self.write({"tests/test_main.py": OWNER})
        self.assertTrue(self.shared(self.problems(before, restored), "tests/test_main.py"))

    def test_main_added_it_during_the_step_merged_in(self):
        run_git(self.repo_path, "checkout", "-q", "-b", self.BRANCH)
        before = self.write({"src/a.py": "x\n"})
        self.on("main")
        self.write({"tests/test_main.py": OWNER})
        self.on(self.BRANCH)
        self.merge_main()
        after = self.write({"tests/test_main.py": FIRST})
        self.assertTrue(self.shared(self.problems(before, after), "tests/test_main.py"))

    def test_main_added_it_during_the_step_fast_forwarded(self):
        run_git(self.repo_path, "branch", self.BRANCH)
        before = self.head(self.BRANCH)
        self.write({"tests/test_main.py": OWNER})
        self.on(self.BRANCH)
        run_git(self.repo_path, "merge", "-q", "--ff-only", "main")
        after = self.write({"tests/test_main.py": FIRST})
        self.assertTrue(self.shared(self.problems(before, after), "tests/test_main.py"))

    def test_main_added_it_after_the_freeze_and_the_planner_restores_its_own(self):
        self.frozen_branch()
        self.on("main")
        self.write({"tests/test_main.py": OWNER})
        self.on(self.BRANCH)
        before = self.merge_main()
        after = self.write({"tests/test_main.py": FIRST, TEST_FILE: FIRST})
        problems = self.problems(before, after)
        self.assertTrue(self.shared(problems, "tests/test_main.py"))
        # Its own check, which main never had, it may restore.
        self.assertFalse(self.overwrote(problems), problems)
        self.assertFalse(any("neither restored" in p for p in problems), problems)

    def test_main_never_taking_the_planners_new_file_leaves_it_the_planners(self):
        """FOR-128 S4-4: what main gained that the branch has not taken is not shared."""

        run_git(self.repo_path, "checkout", "-q", "-b", self.BRANCH)
        before = self.head()
        self.on("main")
        self.write({TEST_FILE: OWNER})
        self.on(self.BRANCH)
        after = self.write({TEST_FILE: FIRST})
        self.assertEqual(self.problems(before, after), [])

    # The planner's frozen file at a path main added too.

    def test_same_path_taken_before_the_step_a_restore_that_drops_mains_test_is_refused(self):
        self.frozen_branch()
        self.on("main")
        self.write({TEST_FILE: OWNER})
        self.on(self.BRANCH)
        before = self.merge_main(resolve={TEST_FILE: OWNER + FIRST})
        after = self.write({TEST_FILE: FIRST})
        problems = self.problems(before, after)
        self.assertTrue(self.overwrote(problems), problems)
        # Accepting it instead is the planner's (or a person's) to do.
        self.assertFalse(self.overwrote(self.problems(before, after, accept=[TEST_FILE])))

    def test_same_path_merged_during_the_step_and_resolved_to_the_restore_is_refused(self):
        self.frozen_branch()
        before = self.head()
        self.on("main")
        self.write({TEST_FILE: OWNER})
        self.on(self.BRANCH)
        after = self.merge_main(resolve={TEST_FILE: FIRST})
        self.assertTrue(self.overwrote(self.problems(before, after)))

    def test_same_path_with_the_same_content_on_main_a_restore_is_the_clean_merge(self):
        self.frozen_branch()
        self.on("main")
        self.write({TEST_FILE: FIRST})
        self.on(self.BRANCH)
        before = self.merge_main(resolve={TEST_FILE: "def test_blank():\n    assert True\n"})
        after = self.write({TEST_FILE: FIRST})
        problems = self.problems(before, after)
        self.assertFalse(self.overwrote(problems), problems)
        # Anything else drops main's version: refused, naming the file.
        other = self.write({TEST_FILE: "def test_blank():\n    assert 2\n"})
        self.assertTrue(self.overwrote(self.problems(before, other)))

    def test_same_path_main_added_but_not_taken_the_restore_is_the_planners(self):
        self.frozen_branch()
        self.on("main")
        self.write({TEST_FILE: OWNER})
        self.on(self.BRANCH)
        before = self.head()
        after = self.write({TEST_FILE: FIRST})
        self.assertEqual(self.problems(before, after), [])

    def test_several_merge_bases_are_all_read(self):
        """A criss-cross: one merge base has main's file, the other has not."""

        run_git(self.repo_path, "checkout", "-q", "-b", self.BRANCH)
        b1 = self.write({"src/a.py": "x\n"})
        self.on("main")
        m1 = self.write({"tests/test_main.py": OWNER})
        self.on(self.BRANCH)
        run_git(self.repo_path, "merge", "-q", "--no-edit", m1)
        self.on("main")
        run_git(self.repo_path, "merge", "-q", "--no-edit", b1)
        self.on(self.BRANCH)
        before = self.head()
        bases = merge_bases(str(self.repo_path), "refs/heads/main", before)
        self.assertEqual(sorted(bases), sorted([b1, m1]))
        after = self.write({"tests/test_main.py": FIRST})
        self.assertTrue(self.shared(self.problems(before, after), "tests/test_main.py"))
        with mock.patch("foreman.engine.plan.merge_bases", return_value=[b1]):
            # Reading only the base without main's file would make it the planner's.
            self.assertFalse(self.shared(self.problems(before, after), "tests/test_main.py"))


class PlannerFilesEngineTests(rev._Planned):
    def test_a_test_main_added_at_the_plans_path_is_not_lost_through_the_engine(self):
        """Main adds the planner's path after the freeze; the planner restores; nothing merges."""

        rev.PlannerOwnFiles.test_a_file_main_added_is_not_overwritten_by_a_restore(self)
        after = self.now()
        self.assertIn("default branch has added or changed since it was frozen", after.blocked_reason)
        self.assertIn(TEST_FILE, after.blocked_reason)
        self.assertEqual((self.repo_path / TEST_FILE).read_text(), OWNER)


# ── 3. Every file a planner has to decide ─────────────────────────────────────


class ManyTouchedFilesTests(rev._Planned):
    COUNT = 40

    def test_every_path_and_some_of_each_diff_is_shown_and_deciding_them_all_is_applied(self):
        paths = [f"tests/test_t{i:02d}.py" for i in range(self.COUNT)]
        body = "".join(f"def test_{i}():\n    assert False, 'message {i}'\n" for i in range(60))

        def planned(*, task, prompt, carried_output):
            self.commit(task, {p: body for p in paths})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], how=f"{paths[0]}::test_0")})

        def touches(*, task, prompt, carried_output):
            self.commit(task, {p: body.replace("False", "True") for p in paths})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def judges(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="done", detail="ok", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], how=f"{paths[0]}::test_0",
                                               accept=[f"./{p}" for p in paths], decision="All right.")})

        executor = self.run_engine({("planner", 1): planned, ("developer", 1): touches, ("planner", 2): judges,
                                    ("developer", 2): self.developed(), ("code_reviewer", 1): approve})
        prompt = executor.capture("planner", 2).prompt
        section = prompt[prompt.index("### Frozen files changed since you froze them"):]
        self.assertIn(f"These {self.COUNT} files were changed after the freeze", section)
        self.assertIn("A plan that leaves a listed file undecided is refused", section)
        listing = section[: section.index("Decide every file listed")]
        for path in paths:
            self.assertIn(f"- `{path}`\n", listing)
            block = section[section.index(f"#### {path}\n```diff\n"):]
            block = block[: block.index("\n```", len(f"#### {path}\n```diff\n"))]
            self.assertIn("-    assert False", block, path)
            self.assertIn("+    assert True", block, path)
        # More than the room holds: the diffs were cut, each to its share.
        self.assertIn("more characters of this diff cut", section)
        after = self.now()
        self.assertEqual(len([e for e in self.store.list_events(task_id=self.task.id) if e.event_type == PLAN_EVENT]), 2)
        self.assertFalse(after.frozen.touched)
        self.assertFalse([e for e in self.store.list_events(task_id=self.task.id) if e.event_type == "engine.plan_refused"])
        self.assertEqual(executor.call_counts.get("developer"), 2, after.blocked_reason)

    def test_the_refusal_tells_the_person_which_files_and_what_to_do(self):
        def touches(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: "def test_blank():\n    assert True\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_engine({("planner", 1): self.planned, ("developer", 1): touches,
                         ("planner", 2): self.replans()})
        reason = self.now().blocked_reason
        self.assertIn(f"'{TEST_FILE}'", reason)
        self.assertIn("foreman task accept-frozen", reason)
        self.assertIn("then unblock", reason)

    def test_the_shipped_planner_says_every_listed_file_must_be_decided(self):
        text = (default_roles_dir() / "planner.toml").read_text()
        self.assertIn("Decide every file it lists", text)
        self.assertIn("refuses a plan\n   that leaves a listed file undecided", text)


# ── 4. Earlier answers ────────────────────────────────────────────────────────


def answer(n, text, *, pending=False, question=None):
    return {"question": question or f"Q{n}?", "text": text, "answered_by": "op", "step": "develop",
            "pending": pending}


class EarlierAnswersTests(unittest.TestCase):
    LONG = "Use these rules.\n" + "rule text\n" * 1000 + "FINAL RULE: never delete rows."

    def test_one_long_answer_is_whole_with_its_lines(self):
        section = earlier_answers_section([answer(0, self.LONG)])
        self.assertIn("FINAL RULE: never delete rows.", section)
        self.assertIn("answered: Use these rules.\n    rule text\n    rule text", section)
        self.assertNotIn("shortened", section)

    def test_an_answer_not_acted_on_is_whole_however_old(self):
        answers = [answer(0, self.LONG, pending=True)] + [answer(n, "y" * 3000) for n in range(1, 12)]
        section = earlier_answers_section(answers)
        self.assertIn("FINAL RULE: never delete rows.", section)
        self.assertIn("y" * 3000, section)  # the latest

    def test_more_than_the_section_holds(self):
        answers = [answer(n, f"A{n} " + "y " * 2000, question=f"Q{n} " + "x " * 1000) for n in range(30)]
        section = earlier_answers_section(answers)
        self.assertIn("older questions shortened", section)
        self.assertIn("older answers shortened", section)
        self.assertIn("older left out", section)
        self.assertIn(WHOLE_TEXT_WHERE, section)
        self.assertIn("A29 " + "y " * 1999 + "y", section)  # the latest, whole
        self.assertIn("Q29 " + "x " * 999 + "x", section)
        self.assertLess(len(section), MAX_EARLIER_SECTION_CHARS + 6500)
        self.assertNotIn("Q0 ", section)

    def test_questions_are_shortened_before_answers(self):
        answers = [answer(n, f"A{n} " + "y" * 500, question=f"Q{n} " + "x" * 900) for n in range(8)]
        section = earlier_answers_section(answers)
        self.assertIn("older questions shortened", section)
        self.assertNotIn("older answers shortened", section)
        self.assertIn("A0 " + "y" * 500, section)


# ── 6. What undoing a piece of FOR-128 breaks ─────────────────────────────────


class RouteReusedWhenChargingTests(OrchestratorTestCase):
    """The route chosen after a step is the one ``_charge_failure`` uses: it is not read again."""

    def test_a_denied_review_reads_its_route_once(self):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        store.initialize()
        self.addCleanup(store.close)
        project, _, task = self.seed_project(store, repo_path=repo_path, test_command="true")
        project.settings["completion_guard_enabled"] = False
        store.save_project(project)

        def develop(*, task, prompt, carried_output):
            tree = self.work_dir(task, repo_path)
            self.write_text(tree / "src" / "a.py", f"x = {len(prompt)}\n")
            self.commit_all(tree, "feat: a")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        import foreman.engine.workflow_runner.transitions as transitions

        with mock.patch.object(transitions, "resolve_route", wraps=transitions.resolve_route) as again:
            executor = ScriptedAgentExecutor({
                ("developer", 1): develop, ("developer", 2): develop,
                ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="deny", detail="S2: no."),
                ("code_reviewer", 2): approve,
            })
            ForemanOrchestrator(store, roles=self.roles, workflows=self.workflows,
                                agent_executor=executor).run_project(project.id)
        self.assertEqual(executor.call_counts.get("code_reviewer"), 2)
        failed = [e for e in store.list_events(task_id=task.id) if e.event_type == "workflow.step_failed"]
        self.assertTrue(failed, "the deny was charged to develop")
        self.assertEqual(again.call_count, 0, "the route was read a second time")


LADDER_ROLE = (default_roles_dir() / "developer.toml").read_text().replace(
    "# model_ladder = [", "model_ladder = [").replace("# escalate_after = 2", "escalate_after = 1")


def ladder_workflow(workflow_id: str = "laddered") -> str:
    """The shipped development workflow, develop capped at 2, a route on its third visit."""

    text = (default_workflows_dir() / "development.toml").read_text()
    text = text.replace('id = "development"', f'id = "{workflow_id}"', 1)
    text = text.replace('id = "develop"\nrole = "developer"', 'id = "develop"\nrole = "developer"\nmax_visits = 2', 1)
    deny = 'from = "review"\ntrigger = "completion:deny"\nto = "develop"'
    assert deny in text
    return text.replace(
        deny,
        'from = "review"\ntrigger = "completion:deny"\nto = "merge_approval"\nwhen = ["visits:develop>=3"]\n\n'
        "[[transitions]]\n" + deny,
        1,
    )


class LadderRoomInLayersTests(OrchestratorTestCase):
    """``layers.py`` gives the ladder's room to every workflow it loads (FOR-128 S4)."""

    def setUp(self):
        super().setUp()
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project, _, _ = self.seed_project(self.store, repo_path=self.repo_path)

    def test_a_project_workflow_saved_and_laid_over_the_shipped_ones(self):
        save_role(self.store, self.project.id, LADDER_ROLE, changed_by="t")
        save_workflow(self.store, self.project.id, ladder_workflow(), changed_by="t")
        self.assertIn("laddered", project_definitions(self.store, self.project.id).workflows)

    def test_a_workspace_workflow_laid_under_a_projects(self):
        save_role(self.store, None, LADDER_ROLE, changed_by="t")
        save_workflow(self.store, None, ladder_workflow(), changed_by="t")
        self.assertIn("laddered", project_definitions(self.store, self.project.id).workflows)

    def test_a_shipped_workflow(self):
        here = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, here, True)
        roles, workflows = here / "roles", here / "workflows"
        shutil.copytree(default_roles_dir(), roles)
        shutil.copytree(default_workflows_dir(), workflows)
        (roles / "developer.toml").write_text(LADDER_ROLE)
        (workflows / "laddered.toml").write_text(ladder_workflow())
        with mock.patch("foreman.definitions.roles.default_roles_dir", return_value=roles), \
                mock.patch("foreman.definitions.workflows.default_workflows_dir", return_value=workflows):
            loaded = project_definitions(self.store, self.project.id)
        self.assertIn("laddered", loaded.workflows)


if __name__ == "__main__":
    unittest.main()
