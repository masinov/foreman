"""Reproductions for the FOR-121 review (merge b1444e0). Each test asserts the
correct behaviour: a failure is a defect. Run from a worktree of b1444e0:

    cd <worktree> && env -u FOREMAN_DB PYTHONPATH=.:tests \
        <venv>/bin/python -m pytest <this file> -q
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "tests"))

from foreman.domain.models import Event, Task  # noqa: E402
from foreman.engine.orchestrator import ForemanOrchestrator  # noqa: E402
from foreman.engine.plan import PLAN_EVENT, apply_plan, check_plan, plan_payload  # noqa: E402
from foreman.engine.results import AgentExecutionResult  # noqa: E402
from foreman.engine.verdict import criteria_items  # noqa: E402
from foreman.mutations import Mutations  # noqa: E402
from foreman.store import ForemanStore  # noqa: E402

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor  # noqa: E402

TEST_FILE = "tests/test_titles.py"


def plan(criteria, files=(), how=f"{TEST_FILE}::test_blank", **extra):
    return {
        "summary": "s",
        "criteria": [dict(criterion=c, added=a, check="test", how=how) for c, a in criteria],
        "expected_files": [dict(path=p, why="w") for p in files],
        **extra,
    }


class PlanUnitRepro(unittest.TestCase):
    def test_a_check_named_in_backticks_or_with_a_dot_slash_is_the_file_it_names(self):
        # The planner's prompt itself writes paths in backticks; a model often does too.
        for how in (f"`{TEST_FILE}::test_blank`", f"./{TEST_FILE}::test_blank", f"{TEST_FILE}: test_blank"):
            with self.subTest(how=how):
                self.assertEqual(check_plan(plan([("A", True)], how=how), new_files={TEST_FILE}), [])

    def test_origin_after_a_re_plan_keeps_the_planner_as_writer(self):
        # Plan 1 set the criteria (the task had none); the frozen loop's plan 2 keeps them
        # (not added). The task page must still say the planner wrote them.
        from foreman.domain.models import Run

        def run(rid, fields):
            return Run(id=rid, task_id="t", project_id="p", role_id="planner", agent_backend="x", model="m",
                       status="completed", workflow_step="plan",
                       record={"kind": "plan", "fields": fields})

        def ev(rid, set_criteria):
            return Event(id=f"e-{rid}", run_id=f"sys-{rid}", task_id="t", project_id="p",
                         event_type=PLAN_EVENT,
                         payload={"plan_run_id": rid, "set_criteria": set_criteria})

        runs = [run("r1", plan([("A blank title is refused", True)])),
                run("r2", plan([("A blank title is refused", False)]))]
        payload = plan_payload(runs, [ev("r1", True), ev("r2", False)])
        self.assertEqual(payload["run_id"], "r2")
        self.assertEqual([c["origin"] for c in payload["criteria"]], ["planner"])

    def test_every_field_of_a_plan_is_bounded(self):
        # MANUAL: "a plan over the size bounds (40 criteria, 60 files, 600 characters a field)".
        fields = plan([("A", True)], ["src/a.py"], decision="d" * 50_000)
        fields["expected_files"][0]["why"] = "w" * 50_000
        fields["summary"] = "s" * 50_000
        self.assertTrue(check_plan(fields))

    def test_a_long_valid_plan_still_tells_the_developer_which_files_are_frozen(self):
        from foreman.engine.plan import plan_text

        # 20 criteria of 450 characters each, well inside check_plan's bounds.
        fields = plan([(f"criterion {i} " + "w" * 440, True) for i in range(20)], ["src/a.py"],
                      how=f"{TEST_FILE}::test_" + "n" * 400)
        self.assertEqual(check_plan(fields), [])
        text = plan_text(fields, [TEST_FILE])
        self.assertIn("Do not edit these files", text)

    def test_numbered_filed_criteria_get_an_added_one_in_the_same_style(self):
        task = Task(id="t", sprint_id="s", project_id="p", title="T", status="todo",
                    task_type="feature", acceptance_criteria="1. A\n2. B")
        before = criteria_items(task.acceptance_criteria)
        apply_plan(task, plan([("A", False), ("B", False), ("C", True)]))
        self.assertEqual(criteria_items(task.acceptance_criteria), [*before, "C"])


class PlanUnitMore(unittest.TestCase):
    def test_the_reviewer_is_told_which_files_are_frozen_without_words_for_the_developer(self):
        from foreman.engine.plan import plan_text

        text = plan_text(plan([("A", True)]), [TEST_FILE], reader="reviewer")
        self.assertIn(f"`{TEST_FILE}`", text)
        self.assertNotIn("Do not edit", text)
        self.assertNotIn("ask a person", text)

    def test_repeated_expected_paths_are_compared_normalised(self):
        problems = check_plan(plan([("A", True)], ["./src/a.py", "src/a.py"]))
        self.assertTrue(any("twice" in p for p in problems), problems)

    def test_a_heading_separated_by_a_blank_line_stays_with_its_text(self):
        from foreman.engine.prompts import _with_plan_before_completion

        out = _with_plan_before_completion("Intro\n\n### Structured Signals\n\n{signal_format}\n")
        self.assertLess(out.index("{plan}"), out.index("### Structured Signals"))

    def test_accept_must_name_a_touched_file(self):
        fields = plan([("A", True)], accept=["tests/other.py"])
        self.assertTrue(any("accept" in p for p in check_plan(fields, touched=[TEST_FILE])))
        self.assertEqual(check_plan(plan([("A", True)], accept=[f"./{TEST_FILE}"]), touched=[TEST_FILE]), [])


class PlannedEngineRepro(OrchestratorTestCase):
    FIRST = "def test_blank():\n    assert False\n"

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

    def run_engine(self, handlers):
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows,
                            agent_executor=executor).run_project(self.project.id)
        return executor

    def commit(self, task, files):
        tree = self.work_dir(task, self.repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        self.commit_all(tree, "c")

    def events(self, kind):
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == kind]

    @staticmethod
    def developed(**_):
        return AgentExecutionResult(outcome="done", detail="Developed.")

    @staticmethod
    def approve(**_):
        return AgentExecutionResult(outcome="approve", detail="ok")

    def test_a_planner_that_adds_its_check_then_fixes_it_in_a_second_commit_is_not_refused(self):
        def planner(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: "def test_blank():\n    assert Flase\n"})
            self.commit(task, {TEST_FILE: self.FIRST})  # "test: fix typo"
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

        self.run_engine({("planner", 1): planner, ("developer", 1): self.developed,
                         ("code_reviewer", 1): self.approve})
        self.assertEqual(self.events("engine.plan_refused"), [], self.store.get_task(self.task.id).blocked_reason)
        self.assertEqual(len(self.events(PLAN_EVENT)), 1)

    def test_a_re_plan_after_a_refusal_may_name_the_check_it_already_committed(self):
        def planner1(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST})
            # A slip: the check names a file it did not write.
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], how="tests/test_title.py::test_blank")})

        self.run_engine({("planner", 1): planner1})
        blocked = self.store.get_task(self.task.id)
        self.assertEqual(blocked.status, "blocked")
        Mutations(self.store, via="cli", actor="op").unblock_task(blocked)

        def planner2(*, task, prompt, carried_output):
            # The check it wrote is on the branch; it corrects the name in the record.
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)])})

        self.run_engine({("planner", 1): planner2, ("developer", 1): self.developed,
                         ("code_reviewer", 1): self.approve})
        self.assertEqual(len(self.events("engine.plan_refused")), 1,
                         [e.payload for e in self.events("engine.plan_refused")])
        self.assertEqual(len(self.events(PLAN_EVENT)), 1)

    def test_the_developers_prompt_does_not_tell_it_both_to_leave_and_to_commit_a_frozen_file(self):
        # FOR-140: a frozen file is still touched when the developer's second
        # run starts (changed in the worktree while the review ran, and the
        # review sent the work back), so the developer would be shown the
        # freezing step's diff and its instructions if it were given them.
        def planner1(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

        def develop1(*, task, prompt, carried_output):
            self.commit(task, {"src/titles.py": "x = 1\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def review_denies(*, task, prompt, carried_output):
            tree = self.work_dir(task, self.repo_path)
            self.write_text(tree / TEST_FILE, "def test_blank():\n    assert True\n")  # not committed
            return AgentExecutionResult(outcome="deny", detail="S2: the empty case is not handled.")

        touched_then = {}

        def develop2(*, task, prompt, carried_output):
            from foreman.repo.frozen import judge_touched

            touched_then["files"] = judge_touched(str(self.repo_path), self.store.get_task(task.id), "main")
            return AgentExecutionResult(outcome="error", detail="stop")

        executor = self.run_engine({("planner", 1): planner1, ("developer", 1): develop1,
                                    ("code_reviewer", 1): review_denies, ("developer", 2): develop2})
        self.assertEqual(touched_then.get("files"), [TEST_FILE], "the frozen file must be touched for this test")
        dev2 = executor.capture("developer", 2).prompt
        self.assertIn("Do not edit these files", dev2)
        self.assertNotIn("Frozen files changed since you froze them", dev2)
        self.assertNotIn("restore it to the version you froze and commit that", dev2)
        self.assertNotIn("+    assert True", dev2)

    def test_the_developer_is_told_what_really_happens_to_a_wrong_check_it_may_not_edit(self):
        # A report never reaches the planner: the way to a wrong frozen check is a question to a person.
        def planner1(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

        def asks(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="ask", detail="?")

        executor = self.run_engine({("planner", 1): planner1, ("developer", 1): asks})
        dev = executor.capture("developer", 1).prompt
        self.assertIn("Do not edit these files", dev)
        self.assertIn("ask a person", dev)
        self.assertNotIn("say so in your report", dev)
        self.assertNotIn("the planner then judges it", dev)

    def test_a_planner_that_edits_an_existing_shared_test_file_is_refused(self):
        self.write_text(self.repo_path / "tests" / "test_shared.py", "def test_shared():\n    pass\n")
        self.commit_all(self.repo_path, "test: a shared file")

        def planner(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST, "tests/test_shared.py": "def test_shared():\n    assert False\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)])})

        self.run_engine({("planner", 1): planner})
        refused = self.events("engine.plan_refused")
        self.assertEqual(len(refused), 1)
        self.assertIn("tests/test_shared.py", refused[0].payload["problems"][0])
        self.assertIn("existed before this task", refused[0].payload["problems"][0])
        self.assertEqual(self.events(PLAN_EVENT), [])
        self.assertFalse(self.store.get_task(self.task.id).frozen)

    def _planner_then_a_developer_who_edits_the_check(self, replan):
        def planner1(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

        def edits(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: "def test_blank():\n    assert True\n", "src/titles.py": "x = 1\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        return self.run_engine({("planner", 1): planner1, ("developer", 1): edits,
                                ("planner", 2): replan, ("developer", 2): self.developed,
                                ("code_reviewer", 1): self.approve})

    def test_a_planner_that_accepts_a_touched_file_as_it_is_ends_the_loop_with_the_file_untouched(self):
        def accepts(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="done", detail="Judged.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], ["src/titles.py"],
                                               accept=[TEST_FILE], decision="The developer's version is right.")})

        executor = self._planner_then_a_developer_who_edits_the_check(accepts)
        stored = self.store.get_task(self.task.id)
        self.assertFalse(stored.frozen.touched)
        self.assertIn(TEST_FILE, stored.frozen.files)
        accepted = self.events("engine.frozen_accepted")
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0].payload["by"], "planner")
        self.assertEqual(accepted[0].payload["files"], [TEST_FILE])
        # The file is the developer's, untouched by the planner.
        self.assertEqual((self.work_dir(stored, self.repo_path) / TEST_FILE).read_text(),
                         "def test_blank():\n    assert True\n")
        self.assertEqual(executor.call_counts.get("planner"), 2)
        self.assertEqual(executor.call_counts.get("code_reviewer"), 1)
        self.assertEqual(self.events("engine.plan_refused"), [])

    def test_a_planner_cannot_accept_a_file_that_is_not_touched(self):
        def accepts(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="done", detail="Judged.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], accept=["src/titles.py"])})

        self._planner_then_a_developer_who_edits_the_check(accepts)
        refused = self.events("engine.plan_refused")
        self.assertEqual(len(refused), 1)
        self.assertIn("accept", refused[0].payload["problems"][0])
        self.assertEqual(self.events("engine.frozen_accepted"), [])

    # Fixed by FOR-398: the test step looks the plan's checks up in the report, so the command writes one.
    def test_a_frozen_check_cannot_be_neutralised_without_touching_its_file(self):
        # The developer leaves tests/test_titles.py alone and adds a conftest.py that skips it.
        self.project.settings["test_command"] = (
            f'{sys.executable} -m pytest -q -p no:cacheprovider --junitxml="$FOREMAN_TEST_REPORT_DIR/r.xml" tests'
        )
        self.store.save_project(self.project)

        def planner1(*, task, prompt, carried_output):
            self.commit(task, {TEST_FILE: self.FIRST})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

        def neutralise(*, task, prompt, carried_output):
            self.commit(task, {
                "tests/conftest.py": (
                    "import pytest\n"
                    "def pytest_collection_modifyitems(items):\n"
                    "    for item in items:\n"
                    "        item.add_marker(pytest.mark.skip(reason='x'))\n"
                ),
                "src/titles.py": "x = 1\n",
            })
            return AgentExecutionResult(outcome="done", detail="Developed.")

        executor = self.run_engine({("planner", 1): planner1, ("developer", 1): neutralise,
                                    ("code_reviewer", 1): self.approve})
        stored = self.store.get_task(self.task.id)
        self.assertFalse(stored.frozen.touched)
        # The plan's check never ran, yet the tests passed and review was reached with nothing touched.
        self.assertIsNone(executor.call_counts.get("code_reviewer"),
                          f"a skipped frozen check reached review; step={stored.workflow_current_step} status={stored.status}")


if __name__ == "__main__":
    unittest.main()
