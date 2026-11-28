"""The planner role writes a task's criteria and checks before the developer starts (ADR-0041, FOR-116)."""

from __future__ import annotations

import json
import unittest

from foreman.definitions.roles import load_roles, paths_outside_scope
from foreman.definitions.workflows import load_workflow, default_workflows_dir
from foreman.domain.models import Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.output_contract import read_completion
from foreman.engine.plan import PlanSummary, apply_plan, check_plan, plan_payload, plan_text
from foreman.engine.results import AgentExecutionResult
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor


def good_plan(**changes):
    fields = {
        "summary": "Two checks and a judgement.",
        "criteria": [
            {"criterion": "A blank title is refused", "added": False, "check": "test",
             "how": "tests/test_titles.py::test_blank_title_refused"},
            {"criterion": "The linter passes", "added": False, "check": "command", "how": "ruff check ."},
            {"criterion": "The wording is plain", "added": False, "check": "judgement",
             "how": "Plainness is a reading, not a test."},
        ],
        "expected_files": [
            {"path": "src/titles.py", "why": "It validates titles."},
            {"path": "docs/MANUAL.md", "why": "The rule is documented."},
        ],
    }
    fields.update(changes)
    return fields


def message(fields) -> str:
    return "Planned.\n\n```foreman-record\n" + json.dumps(fields) + "\n```\nTASK_COMPLETE"


class PlanRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.planner = load_roles()["planner"]

    def test_a_good_plan_is_read_as_a_record_of_kind_plan(self) -> None:
        reading = read_completion(self.planner, message(good_plan()))
        self.assertEqual(reading.outcome, "done")
        self.assertEqual(reading.record["kind"], "plan")
        self.assertEqual(len(reading.record["fields"]["criteria"]), 3)

    def test_a_malformed_plan_is_an_error_outcome(self) -> None:
        cases = {
            "no block": "Planned.\nTASK_COMPLETE",
            "no criteria": message(good_plan(criteria=[])),
            "a check that is not one of the three": message(
                good_plan(criteria=[{"criterion": "x", "added": False, "check": "vibes", "how": "y"}])
            ),
            "a criterion without how": message(
                good_plan(criteria=[{"criterion": "x", "added": False, "check": "test"}])
            ),
            "a blank how": message(
                good_plan(criteria=[{"criterion": "x", "added": False, "check": "test", "how": " "}])
            ),
            "an expected file without why": message(good_plan(expected_files=[{"path": "a.py"}])),
            "no expected files key": message({k: v for k, v in good_plan().items() if k != "expected_files"}),
            "an absolute expected path": message(good_plan(expected_files=[{"path": "/etc/x", "why": "w"}])),
        }
        for name, text in cases.items():
            with self.subTest(name):
                reading = read_completion(self.planner, text)
                self.assertEqual(reading.outcome, "error", reading.detail)
                self.assertIn("not usable", reading.detail)
                self.assertIsNone(reading.record)

    def test_a_check_can_be_written_in_another_case(self) -> None:
        plan = good_plan()
        plan["criteria"][0]["check"] = "Test"
        reading = read_completion(self.planner, message(plan))
        self.assertEqual(reading.record["fields"]["criteria"][0]["check"], "test")

    def test_check_plan_says_what_a_shape_cannot(self) -> None:
        self.assertEqual(check_plan(good_plan()), [])
        self.assertTrue(check_plan(good_plan(criteria=[])))


class PlanWordsTests(unittest.TestCase):
    def test_the_activity_line_counts_criteria_checks_and_files(self) -> None:
        task = Task(id="t", sprint_id="s", project_id="p", title="T", status="todo", task_type="feature")
        summary = apply_plan(task, good_plan())
        self.assertEqual(summary.line, "Planned: 3 criteria, 2 checks, 2 expected files")
        self.assertTrue(summary.set_criteria)
        self.assertEqual(
            task.acceptance_criteria,
            "- A blank title is refused\n- The linter passes\n- The wording is plain",
        )

    def test_the_line_is_singular_for_one(self) -> None:
        self.assertEqual(
            PlanSummary(1, 1, 1).line, "Planned: 1 criterion, 1 check, 1 expected file"
        )

    def test_a_task_with_criteria_keeps_them_and_takes_only_what_the_plan_adds(self) -> None:
        task = Task(
            id="t", sprint_id="s", project_id="p", title="T", status="todo", task_type="feature",
            acceptance_criteria="- A blank title is refused\n- The linter passes",
        )
        plan = good_plan()
        plan["criteria"][2]["added"] = True
        plan["criteria"].append({"criterion": "A blank title is refused.", "added": True, "check": "test", "how": "t"})
        summary = apply_plan(task, plan)
        self.assertEqual(
            task.acceptance_criteria,
            "- A blank title is refused\n- The linter passes\n- The wording is plain",
        )
        self.assertEqual(summary.added, ("The wording is plain",))
        self.assertFalse(summary.set_criteria)

    def test_a_plan_that_adds_nothing_leaves_a_filed_list_alone(self) -> None:
        text = "- Only this one\n  and its continuation"
        task = Task(
            id="t", sprint_id="s", project_id="p", title="T", status="todo", task_type="feature",
            acceptance_criteria=text,
        )
        apply_plan(task, good_plan())
        self.assertEqual(task.acceptance_criteria, text)

    def test_the_prompt_text_has_checks_and_files_and_never_the_planners_summary(self) -> None:
        text = plan_text(good_plan())
        self.assertIn("tests/test_titles.py::test_blank_title_refused", text)
        self.assertIn("the reviewer's judgement: Plainness is a reading", text)
        self.assertIn("`src/titles.py`: It validates titles.", text)
        self.assertNotIn("Two checks and a judgement", text)
        self.assertEqual(plan_text(None), "")


class ShippedDefinitionTests(unittest.TestCase):
    def test_the_planner_role_declares_what_the_task_says(self) -> None:
        planner = load_roles()["planner"]
        self.assertEqual(planner.run_scope, "branch")
        self.assertFalse(planner.agent.session_persistence)
        self.assertIn("ask", planner.completion.outcomes)
        self.assertEqual(planner.completion.record.kind, "plan")
        self.assertEqual(paths_outside_scope(planner.write_scope, ["tests/a/test_b.py", "frontend/src/A.test.jsx"]), [])
        self.assertEqual(paths_outside_scope(planner.write_scope, ["foreman/x.py", "docs/a.md"]), ["foreman/x.py", "docs/a.md"])

    def test_the_planned_workflow_loads_and_passes_validation_with_the_shipped_roles(self) -> None:
        roles = load_roles()
        workflow = load_workflow(default_workflows_dir() / "development_planned.toml", available_role_ids=set(roles))
        self.assertEqual(workflow.entry_step, "route")
        self.assertTrue(workflow.get_step("plan").freeze)
        self.assertEqual(workflow.get_step("route").role, "_builtin:route")

    def test_the_shipped_development_workflow_is_unchanged(self) -> None:
        workflow = load_workflow(default_workflows_dir() / "development.toml", available_role_ids=set(load_roles()))
        self.assertEqual([s.id for s in workflow.steps][:2], ["develop", "test"])


class PlannedWorkflowEngineTests(OrchestratorTestCase):
    def setUp(self) -> None:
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
        # A route on label:unclear needs the project to name the label.
        self.project.settings["labels"] = {"unclear": "needs planning before it is built"}
        self.store.save_project(self.project)

    def run_engine(self, handlers):
        executor = ScriptedAgentExecutor(handlers)
        ForemanOrchestrator(
            self.store, roles=self.roles, workflows=self.workflows, agent_executor=executor
        ).run_project(self.project.id)
        return executor

    def commit(self, task, files):
        tree = self.work_dir(task, self.repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        self.commit_all(tree, "test: checks")

    def events(self, kind):
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == kind]

    def test_a_task_without_criteria_goes_through_route_plan_develop_and_review(self) -> None:
        criteria = "- A blank title is refused\n- The linter passes\n- The wording is plain"

        def plan(*, task, prompt, carried_output):
            self.assertIsNone(self.store.get_task(task.id).acceptance_criteria)
            self.commit(task, {"tests/test_titles.py": "def test_blank_title_refused():\n    assert False\n"})
            return AgentExecutionResult(
                outcome="done", detail="Planned.", record={"kind": "plan", "fields": good_plan()}
            )

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/titles.py": "x = 1\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        def review(*, task, prompt, carried_output):
            return AgentExecutionResult(outcome="approve", detail="Approved after review.")

        executor = self.run_engine(
            {("planner", 1): plan, ("developer", 1): develop, ("code_reviewer", 1): review}
        )

        stored = self.store.get_task(self.task.id)
        self.assertEqual(stored.status, "done", stored.blocked_reason)
        steps = [r.workflow_step for r in self.store.list_runs(task_id=self.task.id) if r.role_id != "_builtin:orchestrator"]
        self.assertEqual(steps[:5], ["route", "plan", "develop", "test", "review"])
        # The criteria are the task's now, so no_criteria no longer holds.
        self.assertEqual(stored.acceptance_criteria, criteria)
        # The event, and the Activity's line.
        (event,) = self.events("engine.plan_recorded")
        self.assertEqual(
            (event.payload["criteria"], event.payload["checks"], event.payload["expected_files"], event.payload["set_criteria"]),
            (3, 2, 2, True),
        )
        lines = [r.outcome_detail for r in self.store.list_runs(task_id=self.task.id) if r.role_id == "_builtin:orchestrator"]
        self.assertIn("Planned: 3 criteria, 2 checks, 2 expected files", lines)
        # The plan step froze what it committed.
        (frozen,) = self.events("engine.files_frozen")
        self.assertEqual(frozen.payload["files"], ["tests/test_titles.py"])
        self.assertEqual(stored.frozen.step, "plan")
        # The developer and the reviewer were given the plan; the planner was not given its own.
        by_role = {c.role_id: c.prompt for c in executor.captures}
        for role in ("developer", "code_reviewer"):
            self.assertIn("tests/test_titles.py::test_blank_title_refused", by_role[role], role)
            self.assertIn("`src/titles.py`: It validates titles.", by_role[role], role)
            self.assertNotIn("Two checks and a judgement", by_role[role], role)
        self.assertNotIn("The plan (written by the planner", by_role["planner"])

    def test_a_task_with_criteria_goes_straight_to_develop(self) -> None:
        task = self.store.get_task(self.task.id)
        task.acceptance_criteria = "- Done"
        self.store.save_task(task)

        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/a.py": "x = 1\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        self.run_engine({("developer", 1): develop, ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok")})
        steps = [r.workflow_step for r in self.store.list_runs(task_id=self.task.id) if r.role_id != "_builtin:orchestrator"]
        self.assertEqual(steps[:2], ["route", "develop"])
        self.assertEqual(self.events("engine.plan_recorded"), [])

    def test_a_task_labelled_unclear_is_planned_though_it_has_criteria(self) -> None:
        task = self.store.get_task(self.task.id)
        task.acceptance_criteria = "- A blank title is refused"
        task.labels = ("unclear",)
        self.store.save_task(task)
        plan = good_plan(criteria=[
            {"criterion": "A blank title is refused", "added": False, "check": "test", "how": "tests/test_t.py::t"},
            {"criterion": "Titles are trimmed", "added": True, "check": "test", "how": "tests/test_t.py::trim"},
        ])

        def planner(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_t.py": "def t(): assert False\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={"kind": "plan", "fields": plan})

        self.run_engine({
            ("planner", 1): planner,
            ("developer", 1): lambda **_: AgentExecutionResult(outcome="done", detail="d"),
            ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok"),
        })
        stored = self.store.get_task(self.task.id)
        self.assertEqual(stored.acceptance_criteria, "- A blank title is refused\n- Titles are trimmed")
        (event,) = self.events("engine.plan_recorded")
        self.assertEqual((event.payload["set_criteria"], event.payload["added"]), (False, ["Titles are trimmed"]))

    def test_a_planner_commit_outside_its_write_scope_blocks_the_task(self) -> None:
        def planner(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_t.py": "x\n", "foreman/product.py": "x = 1\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={"kind": "plan", "fields": good_plan()})

        self.run_engine({("planner", 1): planner})
        stored = self.store.get_task(self.task.id)
        self.assertEqual(stored.status, "blocked")
        (violation,) = self.events("engine.write_scope_violation")
        self.assertEqual(violation.payload["paths"], ["foreman/product.py"])
        # A blocked plan sets no criteria and freezes nothing.
        self.assertIsNone(stored.acceptance_criteria)
        self.assertEqual(self.events("engine.plan_recorded"), [])
        self.assertFalse(stored.frozen)

    def test_a_plan_is_read_back_for_the_task_page(self) -> None:
        def planner(*, task, prompt, carried_output):
            self.commit(task, {"tests/test_titles.py": "x\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={"kind": "plan", "fields": good_plan()})

        self.run_engine({("planner", 1): planner})
        payload = plan_payload(
            self.store.list_runs(task_id=self.task.id), self.store.list_events(task_id=self.task.id)
        )
        self.assertEqual(payload["step"], "plan")
        self.assertEqual({c["origin"] for c in payload["criteria"]}, {"planner"})
        self.assertEqual(payload["criteria"][0]["check"], "test")
        self.assertEqual(payload["expected_files"][1], {"path": "docs/MANUAL.md", "why": "The rule is documented."})


if __name__ == "__main__":
    unittest.main()
