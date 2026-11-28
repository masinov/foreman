"""The planned workflow keeps the plan's checks: a seeing loop, an anchored scope, criteria kept (FOR-121).

Regression tests for the FOR-116 review (the reviewer's reproductions, adapted to what FOR-115 and FOR-120
changed), and the frozen loop through ``development_planned``.
"""

from __future__ import annotations

import unittest

from foreman.definitions.roles import load_roles, paths_outside_scope
from foreman.definitions.routes import parse_fact
from foreman.domain.models import Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.plan import (
    MAX_CRITERIA,
    MAX_PLAN_TEXT_CHARS,
    apply_plan,
    check_plan,
    plan_payload,
    plan_text,
)
from foreman.engine.prompts import _with_plan_before_completion
from foreman.engine.results import AgentExecutionResult
from foreman.engine.verdict import criteria_items
from foreman.history.routes import TaskFacts
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor


def task_with(criteria):
    return Task(id="t", sprint_id="s", project_id="p", title="T", status="todo",
                task_type="feature", acceptance_criteria=criteria)


def plan(criteria, files=(), **extra):
    return {
        "summary": "s",
        "criteria": [
            dict(criterion=c, added=a, check="test", how="tests/test_titles.py::test_blank") for c, a in criteria
        ],
        "expected_files": [dict(path=p, why="w") for p in files],
        **extra,
    }


class PlanUnitTests(unittest.TestCase):
    def test_the_planners_scope_is_anchored_to_test_locations(self):
        scope = load_roles()["planner"].write_scope
        # A product module that happens to be named test_*.py is product code.
        self.assertEqual(
            paths_outside_scope(scope, ["foreman/engine/builtins/test_report.py", "foreman/x_test.py", "conftest.py"]),
            ["foreman/engine/builtins/test_report.py", "foreman/x_test.py", "conftest.py"],
        )
        self.assertEqual(
            paths_outside_scope(
                scope,
                ["tests/test_a.py", "tests/sub/conftest.py", "frontend/src/A.test.jsx",
                 "frontend/src/pages/b.test.js", "frontend/src/testing/render.jsx"],
            ),
            [],
        )
        self.assertEqual(
            paths_outside_scope(scope, ["frontend/src/App.jsx", "frontend/vitest.setup.js"]),
            ["frontend/src/App.jsx", "frontend/vitest.setup.js"],
        )

    def test_the_planners_prompt_shows_its_scope_and_asks_for_failing_checks_in_new_files(self):
        from foreman.definitions.roles import render_prompt

        planner = load_roles()["planner"]
        text = render_prompt(planner, {})
        self.assertIn("- `tests/**`", text)
        self.assertIn("frontend/src/**/*.test.*", text)
        self.assertIn("fails now", text)
        self.assertIn("new test file of your own", text)

    def test_adding_to_unbulleted_criteria_keeps_each_filed_criterion(self):
        task = task_with("The CLI prints X\nThe API returns Y")
        before = criteria_items(task.acceptance_criteria)
        apply_plan(task, plan([("The CLI prints X", False), ("The API returns Y", False), ("Z is logged", True)]))
        self.assertEqual(criteria_items(task.acceptance_criteria), [*before, "Z is logged"])

    def test_adding_to_bulleted_criteria_keeps_bullets(self):
        task = task_with("- A\n- B")
        apply_plan(task, plan([("A", False), ("B", False), ("C", True)]))
        self.assertEqual(task.acceptance_criteria, "- A\n- B\n- C")

    def test_a_distinct_added_criterion_is_not_dropped_as_a_duplicate(self):
        task = task_with("- A blank title is refused")
        summary = apply_plan(task, plan([
            ("A blank title is refused", False),
            ("A blank description is refused", True),
        ]))
        self.assertEqual(summary.added, ("A blank description is refused",))

    def test_an_added_criterion_already_filed_is_not_added_again(self):
        task = task_with("- A blank title is refused")
        summary = apply_plan(task, plan([("a blank title is refused.", True)]))
        self.assertEqual((summary.added, task.acceptance_criteria), ((), "- A blank title is refused"))

    def test_a_criterion_with_a_line_break_is_refused(self):
        problems = check_plan(plan([("Errors are reported\n- with the path", False)]))
        self.assertTrue(any("line break" in p for p in problems), problems)

    def test_a_criterion_not_added_that_the_task_does_not_list_is_refused(self):
        fields = plan([("A blank title is refused", False), ("A blank title gives an error", False)])
        problems = check_plan(fields, filed=["A blank title is refused"])
        self.assertEqual(len(problems), 1)
        self.assertIn("not one the task lists", problems[0])
        self.assertEqual(check_plan(plan([("A blank title is refused", False)]), filed=["- A blank title is refused"]), [])

    def test_paths_are_checked_for_backslashes_and_duplicates(self):
        problems = check_plan(plan([("A", False)], ["src\\a.py", "x.py", "x.py", "../y"]))
        self.assertEqual(len(problems), 3, problems)

    def test_a_test_check_must_name_a_file_the_planner_added(self):
        fields = plan([("A", False)])
        self.assertEqual(check_plan(fields, new_files={"tests/test_titles.py"}), [])
        problems = check_plan(fields, new_files={"tests/test_other.py"})
        self.assertIn("did not add", problems[0])

    def test_a_plan_is_bounded(self):
        many = plan([(f"c{i}", True) for i in range(MAX_CRITERIA + 1)])
        self.assertTrue(any("at most" in p for p in check_plan(many)))
        self.assertTrue(check_plan(plan([("x" * 5000, False)])))
        big = plan([(f"criterion {i} " + "w " * 200, True) for i in range(MAX_CRITERIA)])
        self.assertLessEqual(len(plan_text(big)), MAX_PLAN_TEXT_CHARS + 20)

    def test_the_plan_text_lists_the_frozen_files(self):
        text = plan_text(plan([("A", False)]), ["tests/test_titles.py"])
        self.assertIn("Do not edit these files", text)
        self.assertIn("`tests/test_titles.py`", text)
        self.assertIn("say so in your report or ask", text)
        self.assertNotIn("Frozen files", plan_text(plan([("A", False)])))

    def test_a_role_copy_without_the_plan_gets_it_before_the_completion_instructions(self):
        template = "## Task\nx\n\n### Structured Signals\n{signal_format}\n\n### Your Report\n{record_format}\n"
        out = _with_plan_before_completion(template)
        self.assertLess(out.index("{plan}"), out.index("### Structured Signals"))
        self.assertTrue(out.index("{plan}") > out.index("## Task"))
        self.assertTrue(_with_plan_before_completion("just text").endswith("{plan}\n"))

    def test_unclear_does_not_hold_once_a_plan_was_applied(self):
        from foreman.domain.models import Project

        project = Project(id="p", name="P", repo_path="/x", workflow_id="development_planned")
        task = task_with("- A")
        task.labels = ["unclear"]
        fact = parse_fact("label:unclear")
        self.assertTrue(TaskFacts(project, task).holds(fact))
        self.assertFalse(TaskFacts(project, task, plan_applied=True).holds(fact))


class PlannedEngineTests(OrchestratorTestCase):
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

    def planned(self, task, prompt, carried_output):
        self.commit(task, {"tests/test_titles.py": self.FIRST})
        return AgentExecutionResult(outcome="done", detail="Planned.", record={
            "kind": "plan", "fields": plan([("A blank title is refused", True)], ["src/titles.py"])})

    def replan(self, files=None, decision="", detail="Planned again."):
        def handler(*, task, prompt, carried_output):
            if files:
                self.commit(task, files)
            return AgentExecutionResult(outcome="done", detail=detail, record={
                "kind": "plan",
                "fields": plan([("A blank title is refused", False)], ["src/titles.py"], decision=decision)})
        return handler

    def touch(self, text="def test_blank():\n    assert True\n"):
        def handler(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_titles.py": text, "src/titles.py": f"x = {text.count(chr(10))}\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")
        return handler

    @staticmethod
    def approve(**_):
        return AgentExecutionResult(outcome="approve", detail="ok")

    def test_a_plan_refused_for_write_scope_is_not_shown_as_the_task_plan(self):
        def planner(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_t.py": "x\n", "foreman/product.py": "x = 1\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A", False)], ["foreman/product.py"])})

        self.run_engine({("planner", 1): planner})
        self.assertEqual(self.store.get_task(self.task.id).status, "blocked")
        self.assertIsNone(plan_payload(
            self.store.list_runs(task_id=self.task.id), self.store.list_events(task_id=self.task.id)))

    def test_a_plan_whose_check_names_a_file_it_did_not_add_blocks_and_is_not_applied(self):
        def planner(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_other.py": self.FIRST})  # the check names tests/test_titles.py
            return AgentExecutionResult(outcome="done", detail="Planned.", record={
                "kind": "plan", "fields": plan([("A", True)])})

        self.run_engine({("planner", 1): planner})
        stored = self.store.get_task(self.task.id)
        self.assertEqual(stored.status, "blocked")
        self.assertIn("did not add", stored.blocked_reason)
        self.assertEqual(self.events("engine.plan_recorded"), [])
        self.assertEqual(len(self.events("engine.plan_refused")), 1)
        self.assertFalse(stored.frozen)
        self.assertIsNone(stored.acceptance_criteria)

    def test_the_developer_is_told_the_checks_are_frozen(self):
        executor = self.run_engine({
            ("planner", 1): self.planned,
            ("developer", 1): lambda **kw: AgentExecutionResult(outcome="done", detail="Developed."),
            ("code_reviewer", 1): self.approve,
        })
        dev = executor.capture("developer", 1).prompt
        self.assertIn("Do not edit these files", dev)
        self.assertIn("tests/test_titles.py", dev)
        self.assertNotIn("Planned.", dev)  # the planner's summary is never given

    def test_a_restored_check_goes_back_to_develop_with_the_planners_reason(self):
        why = "Restored: the developer made the check assert True, which checks nothing."
        executor = self.run_engine({
            ("planner", 1): self.planned,
            ("developer", 1): self.touch(),
            ("planner", 2): self.replan({"tests/test_titles.py": self.FIRST}, decision=why, detail="My long reasoning."),
            ("developer", 2): lambda **kw: AgentExecutionResult(outcome="done", detail="Developed."),
            ("code_reviewer", 1): self.approve,
        })
        planner2 = executor.capture("planner", 2)
        self.assertIn("tests/test_titles.py", planner2.prompt)
        self.assertIn("assert True", planner2.prompt)  # the diff
        self.assertIn("Frozen files changed", planner2.prompt)
        dev2 = executor.capture("developer", 2)
        self.assertIn(why, dev2.prompt)
        self.assertNotIn("My long reasoning", dev2.prompt)
        stored = self.store.get_task(self.task.id)
        self.assertFalse(stored.frozen.touched)
        self.assertNotEqual(stored.status, "blocked", stored.blocked_reason)

    def test_a_rewritten_check_is_frozen_again(self):
        new = "def test_blank():\n    assert titles.check('') is False\n"
        executor = self.run_engine({
            ("planner", 1): self.planned,
            ("developer", 1): self.touch(),
            ("planner", 2): self.replan({"tests/test_titles.py": new}, decision="Rewritten: the check was wrong."),
            ("developer", 2): lambda **kw: AgentExecutionResult(outcome="done", detail="Developed."),
            ("code_reviewer", 1): self.approve,
        })
        self.assertIn("Rewritten: the check was wrong.", executor.capture("developer", 2).prompt)
        stored = self.store.get_task(self.task.id)
        self.assertFalse(stored.frozen.touched)
        self.assertIn("tests/test_titles.py", stored.frozen.files)
        self.assertEqual(stored.frozen.pins["tests/test_titles.py"].blob is not None, True)

    def test_a_planner_that_changes_nothing_loops_until_the_cap_and_a_person_decides(self):
        def lazy(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="done", detail="Planned again.", record={
                "kind": "plan", "fields": plan([("A blank title is refused", False)], ["src/titles.py"])})

        texts = iter(range(2, 20))

        def develop(*, task, prompt, carried_output):
            return self.touch(f"def test_blank():\n    assert {next(texts)}\n")(
                task=task, prompt=prompt, carried_output=carried_output)

        executor = self.run_engine({
            ("planner", 1): self.planned,
            ("developer", 1): develop, ("planner", 2): lazy,
            ("developer", 2): develop, ("planner", 3): lazy,
            ("developer", 3): develop,
        })
        stored = self.store.get_task(self.task.id)
        self.assertEqual(stored.status, "blocked")
        self.assertEqual(executor.call_counts.get("planner"), 3)
        self.assertNotEqual(stored.status, "done")
        self.assertTrue(stored.frozen.touched)


if __name__ == "__main__":
    unittest.main()
