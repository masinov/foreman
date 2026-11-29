"""The FOR-128 review's reproductions, kept as regression tests (FOR-140).

Each asserts the correct behaviour of items 1 to 4 of FOR-140: Unblock at a
step's cap, the planner's own files, the files a planner is shown, and earlier
answers; with the ``test_guard_*`` tests. Item 5 is in
``frontend/src/pages/task/PlanBulletedCriterion.test.jsx`` and
``tests/test_criterion_keys.py``. The review's reproductions of older problems
belong to another task and are left out.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from foreman.definitions.layers import save_workflow
from foreman.definitions.question import MAX_ASKS_IN_A_ROW, earlier_answers_section
from foreman.definitions.workflows import default_workflows_dir
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.plan import plan_problems
from foreman.engine.results import AgentExecutionResult
from foreman.history.write_scope import branch_head
from foreman.mutations import Mutations
from foreman.repo.git import GitError, run_git
from foreman.runner.process import EngineShutdown
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

TEST_FILE = "tests/test_titles.py"
FIRST = "def test_blank():\n    assert False\n"
QUESTION = {
    "question": "Which store holds it?",
    "options": ["A table", "A file"],
    "recommendation": {"option": 1, "why": "simpler"},
}


def plan(criteria, files=("src/titles.py",), how=f"{TEST_FILE}::test_blank", **extra):
    return {
        "summary": "s",
        "criteria": [dict(criterion=c, added=a, check="test", how=how) for c, a in criteria],
        "expected_files": [dict(path=p, why="w") for p in files],
        **extra,
    }


def asks(**_):
    return AgentExecutionResult(outcome="ask", detail=QUESTION["question"],
                                record={"kind": "question", "fields": dict(QUESTION)})


class _Planned(OrchestratorTestCase):
    def setUp(self):
        super().setUp()
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project, _, self.task = self.seed_project(
            self.store, repo_path=self.repo_path, workflow_id="development_planned",
            test_command="true", acceptance_criteria=None,
        )
        self.project.settings["completion_guard_enabled"] = False
        self.project.settings["labels"] = {"unclear": "needs planning"}
        self.store.save_project(self.project)
        self.wfs = self.workflows

    def use_workflow(self, change):
        text = (default_workflows_dir() / "development_planned.toml").read_text()
        changed = change(text)
        assert changed != text
        wf = save_workflow(self.store, self.project.id, changed, changed_by="t")
        self.wfs = {**self.workflows, wf.id: wf}

    def commit(self, task, files):
        tree = self.work_dir(task, self.repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        self.commit_all(tree, "c")

    def run_engine(self, handlers):
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(self.store, roles=self.roles, workflows=self.wfs,
                            agent_executor=executor).run_project(self.project.id)
        return executor

    def now(self):
        return self.store.get_task(self.task.id)

    def m(self):
        return Mutations(self.store, via="cli", actor="op")

    def planned(self, *, task, prompt, carried_output):
        self.commit(task, {TEST_FILE: FIRST})
        return AgentExecutionResult(outcome="done", detail="Planned.", record={
            "kind": "plan", "fields": plan([("A blank title is refused", True)])})

    def replans(self, **extra):
        def handler(**_):
            return AgentExecutionResult(outcome="done", detail="Planned again.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], **extra)})
        return handler

    def developed(self, n=1):
        def handler(*, task, prompt, carried_output):
            self.commit(task, {"src/titles.py": f"x = {n}\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")
        return handler

    @staticmethod
    def deny(**_):
        return AgentExecutionResult(outcome="deny", detail="THE REVIEW SAYS the check misses the empty case.")


# ── 1. The cap ────────────────────────────────────────────────────────────────


class CapNothingAccepted(_Planned):
    """A capped freezing step whose frozen files nobody touched and nobody accepted."""

    def test_a_cut_off_planner_at_its_cap_still_plans_when_unblocked(self):
        """SHIPPED workflow. Three engine stops while the planner works (it had
        committed a check) reach the cap; no plan was ever applied."""

        def cut_off(n):
            def handler(*, task, prompt, carried_output):
                if n == 1:
                    self.commit(task, {TEST_FILE: FIRST})
                raise EngineShutdown("SIGTERM")
            return handler

        for n in (1, 2, 3):
            with self.assertRaises(EngineShutdown):
                self.run_engine({("planner", 1): cut_off(n)})
            for run in self.store.list_runs(task_id=self.task.id, status="running"):
                run.status = "killed"  # what the native runner does on a stop
                self.store.save_run(run)
        self.run_engine({})
        capped = self.now()
        self.assertEqual(capped.status, "blocked")
        self.assertIn("its cap", capped.blocked_reason)
        self.assertIsNone(capped.acceptance_criteria)
        self.m().unblock_task(capped)
        after = self.now()
        self.assertEqual(
            after.workflow_current_step, "plan",
            f"no plan was ever applied and nobody accepted anything, yet unblock goes to "
            f"{after.workflow_current_step!r} carrying {after.workflow_carried_output!r}",
        )

    def test_the_same_task_does_not_finish_without_a_plan_or_criteria(self):
        """What follows from it: developer, review and merge on a half-written frozen check."""

        try:
            self.test_a_cut_off_planner_at_its_cap_still_plans_when_unblocked()
        except AssertionError:
            pass
        self.store.expire_resource_leases(
            project_id=self.project.id, resource_type="task", resource_id=self.task.id, force=True)
        executor = self.run_engine({
            ("planner", 1): self.planned,
            ("developer", 1): self.developed(),
            ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")})
        after = self.now()
        self.assertEqual(executor.call_counts.get("planner"), 1,
                         f"never planned; the task is {after.status} at {after.workflow_current_step!r} "
                         f"({after.blocked_reason}), criteria {after.acceptance_criteria!r}, frozen {after.frozen.files}")

    def _review_loops_to_plan(self):
        self.use_workflow(lambda t: t.replace(
            'from = "review"\ntrigger = "completion:deny"\nto = "develop"',
            'from = "review"\ntrigger = "completion:deny"\nto = "plan"'))
        handlers = {("planner", 1): self.planned}
        for n in (1, 2, 3):
            handlers[("developer", n)] = self.developed(n)
            handlers[("code_reviewer", n)] = self.deny
            if n > 1:
                handlers[("planner", n)] = self.replans()
        self.run_engine(handlers)
        capped = self.now()
        self.assertEqual(capped.status, "blocked")
        self.assertEqual(capped.workflow_current_step, "plan")
        self.assertFalse(capped.frozen.touched)
        self.assertIn("THE REVIEW SAYS", capped.workflow_carried_output or "")
        return capped

    def test_custom_workflow_unblock_runs_the_capped_step_once_more_with_its_feedback(self):
        capped = self._review_loops_to_plan()
        self.m().unblock_task(capped)
        after = self.now()
        self.assertEqual(after.workflow_current_step, "plan",
                         "the step must run once more (MANUAL, ADR-0041): nothing was accepted")
        self.assertIn("THE REVIEW SAYS", after.workflow_carried_output or "", "the review's feedback was lost")

    def test_custom_workflow_the_step_after_is_not_told_a_person_accepted_a_change(self):
        capped = self._review_loops_to_plan()
        self.m().unblock_task(capped)
        self.assertNotIn("A person accepted the change", self.now().workflow_carried_output or "")

    def test_custom_workflow_the_reason_is_true(self):
        """With nothing touched there is nothing to accept, and "unblock without
        accepting to run the step once more" is not what unblock does."""

        capped = self._review_loops_to_plan()
        says_once_more = "unblock without accepting to run the step once more" in capped.blocked_reason
        self.m().unblock_task(capped)
        ran_once_more = self.now().workflow_current_step == "plan"
        self.assertEqual(says_once_more and not ran_once_more, False,
                         "the block reason says unblock runs the step once more; it did not")


class CapAccepted(_Planned):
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
        return capped

    def _accept(self, paths=None):
        task = self.now()
        self.m().accept_frozen(
            task, expected_head=branch_head(str(self.repo_path), task.branch_name), paths=paths)

    def test_a_person_who_restored_the_file_is_not_said_to_have_accepted_the_change(self):
        capped = self._capped()
        self.commit(capped, {TEST_FILE: FIRST})
        self.m().unblock_task(self.now())
        self.assertNotIn("A person accepted the change", self.now().workflow_carried_output or "")

    def _facts_after_plan(self):
        self.use_workflow(lambda t: t.replace(
            'from = "plan"\ntrigger = "completion:done"\nto = "develop"',
            'from = "plan"\ntrigger = "completion:done"\nto = "test"\nwhen = ["label:unclear"]\n\n'
            '[[transitions]]\nfrom = "plan"\ntrigger = "completion:done"\nto = "develop"'))
        return self._capped()

    def test_the_reason_names_the_step_unblock_goes_on_to_when_facts_choose_it(self):
        capped = self._facts_after_plan()
        reason = capped.blocked_reason
        self._accept()
        self.m().unblock_task(self.now())
        self.assertIn(f"go on to step {self.now().workflow_current_step!r}", reason)

    def test_the_route_chosen_at_the_cap_is_a_line_in_the_activity(self):
        self._facts_after_plan()
        self._accept()

        def count():
            return sum(1 for e in self.store.list_events(task_id=self.task.id)
                       if e.event_type == "workflow.route_taken" and e.payload["from_step"] == "plan")

        before = count()
        self.m().unblock_task(self.now())
        self.assertEqual(count(), before + 1)

    # Guards (expected to pass).
    def test_guard_accepting_only_some_files_runs_the_planner(self):
        self._capped(files=(TEST_FILE, "tests/test_b.py"))
        self._accept([TEST_FILE])
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().workflow_current_step, "plan")

    def test_guard_content_changed_after_the_acceptance_runs_the_planner(self):
        self._capped()
        self._accept()
        self.commit(self.now(), {TEST_FILE: "def test_blank():\n    pass\n"})
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().workflow_current_step, "plan")

    def test_guard_a_further_touch_after_going_on_is_a_persons_again(self):
        self._capped()
        self._accept()
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().workflow_current_step, "develop")

        def touches(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: "def test_blank():\n    assert 'again'\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        executor = self.run_engine({("developer", 1): touches})
        self.assertIsNone(executor.call_counts.get("planner"))
        self.assertEqual(self.now().status, "blocked")
        self.assertIn("its cap", self.now().blocked_reason)

    def test_guard_reset_visits_runs_the_planner(self):
        self._capped()
        self._accept()
        self.m().unblock_task(self.now(), reset_visits=True)
        self.assertEqual(self.now().workflow_current_step, "plan")

    def test_a_git_error_at_the_unblock_does_not_send_the_planner_over_the_acceptance(self):
        self._capped()
        self._accept()
        with mock.patch("foreman.mutations.tasks.judge_touched", side_effect=GitError("transient")):
            self.m().unblock_task(self.now())
        after = self.now()
        self.assertFalse(after.status == "todo" and after.workflow_current_step == "plan",
                         "a transient git error silently runs the planner over the person's acceptance")


# ── 3. Questions ──────────────────────────────────────────────────────────────


class _Dev(OrchestratorTestCase):
    persist = True

    def setUp(self):
        super().setUp()
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.project, _, self.task = self.seed_project(self.store, repo_path=self.repo_path)
        self.project.settings["completion_guard_enabled"] = False
        self.store.save_project(self.project)
        developer = self.roles["developer"]
        self.roles = {**self.roles, "developer": replace(
            developer, agent=replace(developer.agent, session_persistence=self.persist))}

    def run_engine(self, handlers):
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows,
                            agent_executor=executor).run_project(self.project.id)
        return executor

    @staticmethod
    def asks(**_):
        return AgentExecutionResult(outcome="ask", detail=QUESTION["question"], session_id="s-1",
                                    record={"kind": "question", "fields": dict(QUESTION)})

    def m(self):
        return Mutations(self.store, via="cli", actor="op")

    def now(self):
        return self.store.get_task(self.task.id)


class EarlierAnswersLost(_Dev):
    persist = False

    def test_an_answer_the_step_has_not_acted_on_is_whole_after_a_second_question(self):
        """Without a session, two questions before any work: the first answer
        is only in the bounded section when the work is finally done."""

        long_answer = "Use these rules. " + "rule text " * 200 + "FINAL RULE: never delete rows."
        self.run_engine({("developer", 1): self.asks})
        self.m().answer_question(self.now(), text=long_answer)
        second = self.run_engine({("developer", 1): self.asks})
        self.assertIn("FINAL RULE", second.capture("developer", 1).prompt)
        self.m().answer_question(self.now(), option=1)
        third = self.run_engine({("developer", 1): self.asks})
        self.assertIn("FINAL RULE", third.capture("developer", 1).prompt)

    def test_one_long_answer_is_whole_for_the_reviewer(self):
        answer = "Use these rules. " + "rule text " * 200 + "FINAL RULE: never delete rows."
        section = earlier_answers_section([{"question": "Q", "text": answer, "step": "develop"}])
        self.assertIn("FINAL RULE", section)


# ── 4. Undecided ──────────────────────────────────────────────────────────────


class UndecidedRefusal(_Planned):
    A, B = "tests/test_a.py", "tests/test_b.py"

    def test_a_planner_that_decided_every_file_it_was_shown_is_not_refused(self):
        """The prompt's diff is cut at 12000 characters, and a file past the
        cut is named nowhere in it."""

        big = "".join(f"def test_a{i}():\n    assert False, 'a long enough message {i}'\n" for i in range(160))

        def planned(*, task, prompt, carried_output):
            self.commit(task, {self.A: big, self.B: FIRST})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], how=f"{self.A}::test_a1")})

        def touches(*, task, prompt, carried_output):
            self.commit(task, {self.A: big.replace("False", "True"), self.B: "def test_blank():\n    assert True\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        shown = {}

        def judges(*, task, prompt, carried_output):
            shown.setdefault("a", self.A in prompt)
            shown.setdefault("b", self.B in prompt)
            accept = [f for f in (self.A, self.B) if f in prompt]
            return AgentExecutionResult(outcome="done", detail="ok", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], how=f"{self.A}::test_a1",
                                               accept=accept, decision="Accepted what I was shown.")})

        self.run_engine({("planner", 1): planned, ("developer", 1): touches, ("planner", 2): judges,
                         ("developer", 2): self.developed(5), ("planner", 3): judges,
                         ("developer", 3): self.developed(6),
                         ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")})
        self.assertTrue(shown["a"])
        reason = self.now().blocked_reason or ""
        self.assertNotIn("neither restored", reason,
                         f"refused for a file its prompt never named (shown: {shown})")

    def _judging(self, developer_files, judge):
        def touches(*, task, prompt, carried_output):
            developer_files(task)
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_engine({("planner", 1): self.planned, ("developer", 1): touches, ("planner", 2): judge,
                         ("developer", 2): self.developed(5),
                         ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")})
        return self.now()

    def test_guard_an_accepted_deletion_is_decided(self):
        def deletes(task):
            tree = self.work_dir(task, self.repo_path)
            (tree / TEST_FILE).unlink()
            self.commit_all(tree, "del")

        after = self._judging(deletes, self.replans(accept=[TEST_FILE], decision="ok"))
        self.assertNotIn("refused", after.blocked_reason or "")

    def test_guard_a_rename_undone_is_decided(self):
        def renames(task):
            tree = self.work_dir(task, self.repo_path)
            self.git(tree, "mv", TEST_FILE, "tests/test_moved.py")
            self.commit_all(tree, "mv")

        def undo(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.git(tree, "mv", "tests/test_moved.py", TEST_FILE)
            self.commit_all(tree, "mv back")
            return self.replans(decision="Restored")()

        after = self._judging(renames, undo)
        self.assertNotIn("refused", after.blocked_reason or "")

    def test_guard_an_uncommitted_touch_discarded_is_decided(self):
        def dirties(task):
            self.commit(task, {"src/titles.py": "x = 1\n"})
            self.write_text(self.work_dir(task, self.repo_path) / TEST_FILE, "assert True\n")

        def discards(*, task, prompt, carried_output):
            self.git(self.work_dir(task, self.repo_path), "checkout", "--", TEST_FILE)
            return self.replans(decision="Discarded")()

        after = self._judging(dirties, discards)
        self.assertNotIn("refused", after.blocked_reason or "")

    def test_accept_written_with_a_leading_dot_is_decided(self):
        """plan_problems normalises the path (``./a`` is ``a``), accept_frozen does not."""

        after = self._judging(
            lambda task: self.commit(task, {TEST_FILE: "assert True\n"}),
            self.replans(accept=["./" + TEST_FILE], decision="ok"))
        self.assertNotIn("refused", after.blocked_reason or "")

    def test_guard_a_refused_judgement_applies_and_freezes_nothing(self):
        before = {}

        def touch(task):
            before["pins"] = dict(self.now().frozen.pins)
            self.commit(task, {TEST_FILE: "assert True\n"})

        def lazy(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_new.py": FIRST})
            return AgentExecutionResult(outcome="done", detail="p", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False), ("Another", True)])})

        after = self._judging(touch, lazy)
        self.assertIn("neither restored", after.blocked_reason)
        self.assertEqual(dict(after.frozen.pins), before["pins"])
        self.assertNotIn("Another", after.acceptance_criteria)
        # The person can accept and unblock.
        self.m().accept_frozen(after, expected_head=branch_head(str(self.repo_path), after.branch_name))
        self.m().unblock_task(self.now())
        self.assertEqual(self.now().status, "todo")


# ── 5. The planner's own files ────────────────────────────────────────────────


class PlannerOwnFiles(_Planned):
    def test_a_file_main_added_and_the_planner_merged_in_is_not_the_planners(self):
        """Engine: main gains a test while the planner works; the planner
        merges main, then edits that test. It is main's file."""

        shared = "tests/test_shared.py"

        def planner(*, task, prompt, carried_output):
            self.write_text(self.repo_path / shared, "def test_owner():\n    assert 1 == 1\n")
            self.commit_all(self.repo_path, "test: main's own test")
            tree = self.work_dir(task, self.repo_path)
            self.git(tree, "merge", "--no-edit", "main")
            self.commit(task, {shared: FIRST})  # overwrites main's test
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan",
                "fields": plan([("A blank title is refused", True)], how=f"{shared}::test_blank")})

        self.run_engine({
            ("planner", 1): planner, ("developer", 1): self.developed(),
            ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")})
        after = self.now()
        self.assertNotIn(shared, after.frozen.files, "main's test was overwritten and frozen as the planner's")
        self.assertIn("a file that existed before this task", after.blocked_reason or "")

    def test_a_file_main_added_is_not_overwritten_by_a_restore(self):
        """Main adds the planner's path after the branch left it. The developer
        resolves the add/add conflict keeping both tests; the planner "restores
        what it froze", which drops main's test, and the task merges."""

        owner = "def test_owner():\n    assert 1 == 1\n"

        def planner(*, task, prompt, carried_output):
            self.write_text(self.repo_path / TEST_FILE, owner)
            self.commit_all(self.repo_path, "test: main's own test")
            return self.planned(task=task, prompt=prompt, carried_output=carried_output)

        def resolves(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            run_git(tree, "merge", "--no-edit", "main", check=False)
            self.write_text(tree / TEST_FILE, owner + FIRST)
            self.write_text(tree / "src/titles.py", "x = 1\n")
            self.commit_all(tree, "merge main, both tests kept")
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def restores(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: FIRST})
            return self.replans(decision="Restored what I froze.")()

        approve = lambda **_: AgentExecutionResult(outcome="approve", detail="ok")  # noqa: E731
        self.run_engine({("planner", 1): planner, ("developer", 1): resolves, ("planner", 2): restores,
                         ("developer", 2): self.developed(2), ("code_reviewer", 1): approve})
        after = self.now()
        self.assertFalse(
            after.status != "blocked" or "waiting" in (after.blocked_reason or "").lower()
            or after.workflow_current_step == "merge_approval",
            f"main's test was dropped by the planner's restore and the task is {after.status} at "
            f"{after.workflow_current_step!r} ({after.blocked_reason}); main's file now: "
            f"{(self.repo_path / TEST_FILE).read_text()!r}")

    def test_the_same_after_a_fast_forward_merge(self):
        repo = self.repo_path
        self.task.branch_name = "feat/plan"
        run_git(repo, "branch", "feat/plan")
        before = run_git(repo, "rev-parse", "feat/plan").stdout.strip()
        self.write_text(repo / TEST_FILE, "def test_owner():\n    assert 1 == 1\n")
        self.commit_all(repo, "test: main's own")
        run_git(repo, "checkout", "-q", "feat/plan")
        run_git(repo, "merge", "-q", "--ff-only", "main")
        self.write_text(repo / TEST_FILE, FIRST)
        self.commit_all(repo, "test: overwrite")
        after = run_git(repo, "rev-parse", "HEAD").stdout.strip()
        problems = plan_problems(str(repo), self.task, plan([("A", True)]),
                                 before=before, after=after, default_branch="main")
        self.assertTrue(any("existed before this task" in p for p in problems), problems)

    def test_guard_a_file_taken_before_the_step_is_shared(self):
        repo = self.repo_path
        self.task.branch_name = "feat/plan"
        run_git(repo, "checkout", "-q", "-b", "feat/plan")
        self.write_text(repo / "src" / "a.py", "x\n")
        self.commit_all(repo, "feat: a")
        run_git(repo, "checkout", "-q", "main")
        self.write_text(repo / TEST_FILE, "def test_owner():\n    assert 1 == 1\n")
        self.commit_all(repo, "test: main's own")
        run_git(repo, "checkout", "-q", "feat/plan")
        run_git(repo, "merge", "-q", "--no-edit", "main")
        before = run_git(repo, "rev-parse", "HEAD").stdout.strip()
        self.write_text(repo / TEST_FILE, FIRST)
        self.commit_all(repo, "test: overwrite")
        after = run_git(repo, "rev-parse", "HEAD").stdout.strip()
        problems = plan_problems(str(repo), self.task, plan([("A", True)]),
                                 before=before, after=after, default_branch="main")
        self.assertTrue(any("existed before this task" in p for p in problems), problems)


class BulletedCriterion(_Planned):
    def test_guard_the_engine_accepts_a_criterion_copied_with_its_bullet(self):
        """The page (Plan.jsx criterionKey) does not: see the frontend repro."""

        from foreman.engine.plan import check_plan, plan_payload  # noqa: F401

        self.assertEqual(check_plan(plan([("- A blank title is refused", False)]),
                                    filed=["A blank title is refused"]), [])


class AsksStayBounded(_Dev):
    def test_guard_after_an_unblock_the_bound_holds_again_across_restarts(self):
        for _ in range(2):
            self.run_engine({("developer", 1): self.asks})
            for _ in range(MAX_ASKS_IN_A_ROW):
                self.m().answer_question(self.now(), option=1)
                self.run_engine({("developer", 1): self.asks})  # a new engine each time
            self.assertIn("questions in a row", self.now().blocked_reason)
            self.assertIn("asked 4 questions", self.now().blocked_reason)
            self.assertIn("Which store holds it?", self.now().blocked_reason)
            self.m().unblock_task(self.now())


class Wiring(_Planned):
    def test_guard_a_reviewer_on_the_branch_is_not_told_not_to_edit(self):
        reviewer = self.roles["code_reviewer"]
        self.roles = {**self.roles, "code_reviewer": replace(reviewer, run_scope="branch")}
        executor = self.run_engine({
            ("planner", 1): self.planned, ("developer", 1): self.developed(),
            ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")})
        self.assertNotIn("Do not edit these files", executor.capture("code_reviewer", 1).prompt)
        self.assertIn(TEST_FILE, executor.capture("code_reviewer", 1).prompt)
        self.assertIn("Do not edit these files", executor.capture("developer", 1).prompt)
