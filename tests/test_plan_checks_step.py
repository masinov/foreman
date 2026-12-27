"""The test step fails when a check of the task's plan did not run and pass, whatever the command's exit (FOR-398)."""

from __future__ import annotations

import sys

import pytest

from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.services.task_reads import TaskReads
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

CHECK_FILE = "tests/test_titles.py"
CHECK = f"{CHECK_FILE}::test_blank"
#: Passes once the developer has written the module.
CHECK_TEXT = "from pathlib import Path\n\ndef test_blank():\n    assert Path('src/titles.py').exists()\n"
#: A class expanded as `parameterized_class` does it: the class itself is left without its tests.
EXPANDED_TEXT = """import sys, unittest
from pathlib import Path

def expanded(cls):
    module = sys.modules[cls.__module__]
    for number in range(2):
        setattr(module, f"{cls.__name__}_{number}", type(f"{cls.__name__}_{number}", (cls,), dict(cls.__dict__)))
    del cls.test_blank
    return cls

@expanded
class TitleTests(unittest.TestCase):
    def test_blank(self):
        self.assertTrue(Path("src/titles.py").exists())
"""
PYTEST = f'{sys.executable} -m pytest -q -p no:cacheprovider --junitxml="$FOREMAN_TEST_REPORT_DIR/r.xml"'

SKIP = {
    "tests/conftest.py": (
        "import pytest\n"
        "def pytest_collection_modifyitems(items):\n"
        "    for item in items:\n"
        "        if 'titles' in item.nodeid:\n"
        "            item.add_marker(pytest.mark.skip(reason='x'))\n"
    )
}
DESELECT = {"pytest.ini": f"[pytest]\naddopts = --deselect {CHECK}\n"}
IGNORE = {"pytest.ini": f"[pytest]\naddopts = --ignore={CHECK_FILE}\n"}


class PlanChecksStepTests(OrchestratorTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo_path, db_path = self.create_workspace()
        self.initialize_repo(self.repo_path)
        self.store = ForemanStore(db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)

    def seed(self, test_command: str, **task):
        self.project, _, self.task = self.seed_project(
            self.store, repo_path=self.repo_path, workflow_id="development_planned",
            test_command=test_command, **{"acceptance_criteria": None, **task},
        )
        self.project.settings["labels"] = {"unclear": "needs planning"}
        self.store.save_project(self.project)

    def commit(self, task, files, *, gone=()):
        tree = self.work_dir(task, self.repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        for name in gone:
            (tree / name).unlink()
        self.commit_all(tree, "c")

    def plans(self, check="test", how=CHECK, text=CHECK_TEXT):
        def planner(*, task, prompt, carried_output):
            self.commit(task, {CHECK_FILE: text, "tests/test_other.py": "def test_other():\n    pass\n"})
            return AgentExecutionResult(outcome="done", detail="Planned.", record={"kind": "plan", "fields": {
                "summary": "s",
                "criteria": [dict(criterion="A blank title is refused", added=True, check=check, how=how)],
                "expected_files": [],
            }})

        return planner

    def develops(self, files, gone=()):
        def developer(*, task, prompt, carried_output):
            self.commit(task, files, gone=gone)
            return AgentExecutionResult(outcome="done", detail="Developed.")

        return developer

    def run_engine(self, *developers, planner=None):
        executor = ScriptedAgentExecutor({
            **({("planner", 1): planner} if planner else {}),
            **{("developer", n): handler for n, handler in enumerate(developers, start=1)},
            ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok"),
        })
        ForemanOrchestrator(
            self.store, roles=self.roles, workflows=self.workflows, agent_executor=executor
        ).run_project(self.project.id)
        return executor

    def facts(self, name="tests.plan_checks"):
        return self.store.facts(self.task.id, names=[name])

    def assert_sent_back(self, neutralised: dict, word: str) -> None:
        """The run exits 0 without the check; the developer is told, and what it then does passes."""

        self.seed(f"{PYTEST} tests")
        executor = self.run_engine(
            self.develops({"src/titles.py": "x = 1\n", **neutralised}),
            self.develops({}, gone=list(neutralised)),
            planner=self.plans(),
        )
        carried = executor.capture("developer", 2).carried_output
        self.assertIn(f"{CHECK}: {word}", carried)
        self.assertIn("(exit 0)", carried)
        self.assertEqual(executor.call_counts["planner"], 1)  # nothing frozen was touched

        first, second = self.facts()
        self.assertEqual((first.value["outcome"], second.value["outcome"]), ("failed", "passed"))
        results = self.facts("tests.result")
        self.assertEqual([fact.value["exit_code"] for fact in results], [0, 0])
        self.assertEqual([f.subject for f in (first, second)], [f.subject for f in results])
        self.assertEqual({(f.level, f.actor) for f in (first, second)}, {("engine_ran", "_builtin:run_tests")})
        self.assertIn(
            "The plan's test checks (1) are all in the test report as passed.",
            executor.capture("code_reviewer", 1).prompt,
        )
        # The move back names what it was read from.
        moves = [m for m in self.store.transitions(self.task.id) if m.from_step == "test"]
        self.assertIn(first.id, [item["id"] for item in moves[0].rested_on])

    def test_a_check_skipped_in_a_conftest_goes_back_to_develop(self) -> None:
        self.assert_sent_back(SKIP, "skipped")

    def test_a_check_deselected_goes_back_to_develop(self) -> None:
        self.assert_sent_back(DESELECT, "not in the test report")

    def test_a_check_whose_file_a_config_leaves_out_goes_back_to_develop(self) -> None:
        self.assert_sent_back(IGNORE, f"not in the test report (the reports have no test of {CHECK_FILE}")

    def test_a_check_that_fails_in_a_command_that_exits_0_goes_back_to_develop(self) -> None:
        self.seed(f"{PYTEST} tests || true")
        executor = self.run_engine(
            self.develops({"src/other.py": ""}), self.develops({"src/titles.py": ""}), planner=self.plans()
        )
        self.assertIn(f"{CHECK}: failed", executor.capture("developer", 2).carried_output)

    def test_a_failed_check_is_shown_as_failed_tests(self) -> None:
        self.seed(f"{PYTEST} tests")

        def stops(*, task, prompt, carried_output):
            shown = TaskReads(self.store).get_checks(task.id).facts.tests
            self.assertEqual((shown.status, shown.exit_code, shown.plan_checks.outcome), ("failed", 0, "failed"))
            self.assertEqual([(c.how, c.outcome) for c in shown.plan_checks.checks], [(CHECK, "skipped")])
            return AgentExecutionResult(outcome="blocked", detail="stop")

        executor = self.run_engine(
            self.develops({"src/titles.py": "x = 1\n", **SKIP}), stops, planner=self.plans()
        )
        self.assertEqual(executor.call_counts["developer"], 2)

    def test_without_a_report_the_task_goes_on_and_everybody_is_told(self) -> None:
        self.seed(f"{sys.executable} -m pytest -q -p no:cacheprovider tests")
        executor = self.run_engine(self.develops({"src/titles.py": "x = 1\n"}), planner=self.plans())
        [fact] = self.facts()
        self.assertEqual(fact.value["outcome"], "not_matched")
        prompt = executor.capture("code_reviewer", 1).prompt
        self.assertIn("Foreman could not tell whether 1 of the plan's 1 test check ran and passed", prompt)
        self.assertIn("run each of them before approving", prompt)
        [step] = [run for run in self.store.list_runs(task_id=self.task.id) if run.role_id == "_builtin:run_tests"]
        self.assertIn("FOREMAN_TEST_REPORT_DIR", step.outcome_detail)

    def goes_on_with(self, name: str) -> tuple[dict, str]:
        """The check's record and the reviewer's prompt, when a run where all passed was not sent back."""

        self.seed(f"{PYTEST} tests")
        executor = self.run_engine(
            self.develops({"src/titles.py": "x = 1\n"}),
            planner=self.plans(how=f"{CHECK_FILE}::{name}", text=EXPANDED_TEXT),
        )
        self.assertEqual((executor.call_counts["developer"], executor.call_counts["code_reviewer"]), (1, 1))
        [fact] = self.facts()
        return fact.value["checks"][0], executor.capture("code_reviewer", 1).prompt

    def test_a_check_in_a_parametrised_class_passes(self) -> None:
        check, _ = self.goes_on_with("TitleTests::test_blank")
        self.assertEqual(check["outcome"], "passed")

    def test_a_check_whose_class_is_written_wrong_goes_on_and_the_reviewer_is_told(self) -> None:
        check, prompt = self.goes_on_with("TitlesTests::test_blank")
        self.assertEqual(check["outcome"], "not_matched")
        self.assertIn("under another class or title than 'TitlesTests::test_blank'", prompt)

    def test_a_plan_with_no_test_check_is_as_before(self) -> None:
        self.seed(f"{PYTEST} tests")
        executor = self.run_engine(
            self.develops({"src/titles.py": "x = 1\n", **SKIP}),
            planner=self.plans(check="command", how="python -m tool"),
        )
        self.assertEqual((executor.call_counts["developer"], executor.call_counts["code_reviewer"]), (1, 1))
        self.assertEqual(self.facts(), [])

    def test_a_task_without_a_plan_is_as_before(self) -> None:
        self.seed(f"{PYTEST} tests", acceptance_criteria="- It works")
        executor = self.run_engine(self.develops({"src/titles.py": "x = 1\n", "tests/test_a.py": CHECK_TEXT, **SKIP}))
        self.assertEqual((executor.call_counts["developer"], executor.call_counts["code_reviewer"]), (1, 1))
        self.assertEqual(self.facts(), [])
        [event] = [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == "engine.test_run"]
        self.assertNotIn("plan_checks", event.payload)


if __name__ == "__main__":
    pytest.main([__file__])
