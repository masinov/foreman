"""A plan is refused for its length only by one limit against runaway output (finding FOR-F251, FOR-325)."""

from __future__ import annotations

import json
import re
import unittest

from foreman.definitions.roles import load_roles, render_prompt
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.output_contract import contract_retry_reason, read_completion, retry_correction
from foreman.engine.plan import (
    MAX_PLAN_CHARS,
    MAX_PLAN_TEXT_CHARS,
    MIN_WHY_CHARS,
    PLAN_TOO_LONG,
    check_plan,
    plan_decision,
    plan_size,
    plan_text,
)
from foreman.engine.results import AgentExecutionResult
from foreman.store import ForemanStore

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor

TEST_FILE = "tests/test_titles.py"


def words(name: str, chars: int) -> str:
    """Text of ``chars`` characters that ends in its own word, so a cut one is seen."""

    end = f" end-of-{name}"
    return ("word " * chars)[: chars - len(end)] + end


def criterion(text: str, how: str = f"{TEST_FILE}::test_blank", *, added: bool = True) -> dict:
    return {"criterion": text, "added": added, "check": "test", "how": how}


def plan(criteria, files=(("src/titles.py", "It validates titles."),), **extra) -> dict:
    return {
        "summary": "s",
        "criteria": list(criteria),
        "expected_files": [{"path": path, "why": why} for path, why in files],
        **extra,
    }


def long_plan() -> dict:
    """Every field several thousand characters, over 40 criteria and over 60 files, under the limit."""

    return plan(
        [
            criterion(words("criterion", 4000), f"{TEST_FILE}::test_blank {words('how', 4000)}"),
            *(criterion(f"Rule {i} holds", f"{TEST_FILE}::test_{i}") for i in range(44)),
        ],
        [
            ("src/" + "d" * 3000 + "/end-of-path.py", words("why", 5000)),
            *((f"src/module_{i}.py", words(f"why-{i}", 400)) for i in range(69)),
        ],
        summary=words("summary", 5000),
        decision=words("decision", 5000),
    )


def too_long_plan(extra: int = 0) -> dict:
    return plan([criterion("A blank title is refused")], [("src/titles.py", "x" * (MAX_PLAN_CHARS + extra))])


def message(fields: dict) -> str:
    return "Planned.\n\n```foreman-record\n" + json.dumps(fields) + "\n```\nTASK_COMPLETE"


class PlanLengthTests(unittest.TestCase):
    def assert_states_everything(self, fields: dict, text: str, frozen=()) -> None:
        for entry in fields["criteria"]:
            self.assertIn(entry["criterion"], text)
            self.assertIn(entry["how"], text)
        for entry in fields["expected_files"]:
            self.assertIn(f"- `{entry['path']}`: ", text)
        for path in frozen:
            self.assertIn(f"- `{path}`", text)

    def test_no_field_and_no_count_is_refused_for_its_length(self) -> None:
        self.assertLess(plan_size(long_plan()), MAX_PLAN_CHARS)
        self.assertEqual(check_plan(long_plan()), [])

    def test_the_limit_is_on_the_whole_plan_and_the_refusal_gives_both_numbers(self) -> None:
        fields = plan([criterion("A")], [("a.py", "")])
        fields["expected_files"][0]["why"] = "x" * (MAX_PLAN_CHARS - plan_size(fields))
        self.assertEqual(check_plan(fields), [])
        fields["expected_files"][0]["why"] += "x"
        (problem,) = check_plan(fields)
        self.assertIn(PLAN_TOO_LONG, problem)
        self.assertIn(str(MAX_PLAN_CHARS + 1), problem)
        self.assertIn(str(MAX_PLAN_CHARS), problem.replace(str(MAX_PLAN_CHARS + 1), ""))

    def test_a_plan_over_the_limit_is_told_its_size_alone(self) -> None:
        fields = too_long_plan()
        fields["expected_files"] += [{"path": "/etc/x", "why": "w"}] * 50
        self.assertEqual(len(check_plan(fields)), 1)

    def test_a_long_plan_is_given_whole_but_for_the_explanations(self) -> None:
        fields = long_plan()
        frozen = [f"tests/test_frozen_{i}.py" for i in range(80)]
        for reader in ("developer", "reviewer"):
            with self.subTest(reader):
                text = plan_text(fields, frozen, reader=reader)
                self.assert_states_everything(fields, text, frozen)
                self.assertIn("44. ", text)
                self.assertNotIn("(cut)", text)
                whys = re.findall(r"^- `src/[^`]*`: (.*)$", text, re.MULTILINE)
                self.assertEqual(len(whys), 70)
                for why, entry in zip(whys, fields["expected_files"]):
                    # Whole, or shown to be shortened, and never to less than a sentence or two.
                    self.assertTrue(why == entry["why"] or why.endswith("… (shortened)"), why[-40:])
                    self.assertGreaterEqual(len(why), MIN_WHY_CHARS - 1)
                self.assertTrue(whys[0].endswith("… (shortened)"))

    def test_only_the_longest_explanations_are_shortened_to_the_room_there_is(self) -> None:
        fields = plan(
            [criterion("A")],
            [("a.py", "Short."), ("b.py", words("b", 30_000)), ("c.py", words("c", 30_000)), ("d.py", words("d", 900))],
        )
        text = plan_text(fields)
        self.assertLessEqual(len(text), MAX_PLAN_TEXT_CHARS)
        self.assertGreater(len(text), MAX_PLAN_TEXT_CHARS - 200)
        self.assertIn("- `a.py`: Short.\n", text)
        self.assertIn("end-of-d", text)
        self.assertEqual(text.count("… (shortened)"), 2)

    def test_a_plan_that_is_not_long_keeps_a_long_explanation_whole(self) -> None:
        self.assertIn("end-of-why", plan_text(plan([criterion("A")], [("a.py", words("why", 9000))])))

    def test_a_command_is_given_as_it_was_written(self) -> None:
        entry = {"criterion": "It prints", "added": True, "check": "command", "how": "grep 'a  b' x\ndiff a b"}
        self.assertIn("command: grep 'a  b' x\n     diff a b", plan_text(plan([entry])))

    def test_the_planners_decision_reaches_the_developer_whole(self) -> None:
        self.assertIn("end-of-decision", plan_decision(long_plan()))

    def test_the_correction_states_the_size_and_the_limit_and_other_refusals_keep_theirs(self) -> None:
        planner = load_roles()["planner"]

        def reason_for(fields):
            reading = read_completion(planner, message(fields))
            self.assertEqual(reading.outcome, "error")
            result = AgentExecutionResult(outcome=reading.outcome, detail=reading.detail)
            return contract_retry_reason(planner, result), reading.detail

        reason, detail = reason_for(too_long_plan())
        self.assertEqual(reason, "plan_too_long")
        told = retry_correction(planner, reason, refusal=detail)
        self.assertIn(f"{plan_size(too_long_plan())} characters", told)
        self.assertIn(f"at most {MAX_PLAN_CHARS}", told)
        self.assertIn("`TASK_COMPLETE`", told)
        reason, _ = reason_for(plan([criterion("A")], [("/etc/x", "w")]))
        self.assertEqual(reason, "record_format")

    def test_the_planners_prompt_asks_for_short_explanations_and_says_why(self) -> None:
        text = " ".join(render_prompt(load_roles()["planner"], {}).split())
        self.assertIn("a `why` is a sentence or two, because the developer and the reviewer are given your plan", text)
        self.assertIn("what is checked and where, not how to build it", text)


class PlanLengthEngineTests(OrchestratorTestCase):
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
        self.project.settings["labels"] = {"unclear": "needs planning before it is built"}
        self.store.save_project(self.project)

    def planner(self, fields, *, commits: bool = True):
        """A planner's turn: its commit, and its final message read as the engine reads it."""

        def turn(*, task, prompt, carried_output):
            if commits:
                self.commit(task, {TEST_FILE: "def test_blank():\n    assert False\n"})
            reading = read_completion(self.roles["planner"], message(fields))
            return AgentExecutionResult(outcome=reading.outcome, detail=reading.detail, record=reading.record)

        return turn

    def commit(self, task, files) -> None:
        tree = self.work_dir(task, self.repo_path)
        for name, text in files.items():
            self.write_text(tree / name, text)
        self.commit_all(tree, "test: checks")

    def run_engine(self, *planner_turns):
        def develop(*, task, prompt, carried_output):
            self.commit(task, {"src/titles.py": "x = 1\n"})
            return AgentExecutionResult(outcome="done", detail="Developed.")

        executor = ScriptedAgentExecutor({
            **{("planner", i): turn for i, turn in enumerate(planner_turns, start=1)},
            ("developer", 1): develop,
            ("code_reviewer", 1): lambda **_: AgentExecutionResult(outcome="approve", detail="ok"),
        })
        ForemanOrchestrator(
            self.store, roles=self.roles, workflows=self.workflows, agent_executor=executor
        ).run_project(self.project.id)
        return executor, self.store.get_task(self.task.id)

    def events(self, kind):
        return [e for e in self.store.list_events(task_id=self.task.id) if e.event_type == kind]

    def test_a_plan_long_in_every_field_and_list_is_applied_and_the_task_goes_on(self) -> None:
        executor, task = self.run_engine(self.planner(long_plan()))
        self.assertEqual(task.status, "done", task.blocked_reason)
        self.assertEqual(len(self.events("engine.plan_recorded")), 1)
        self.assertEqual(self.events("engine.output_contract_retry"), [])
        for role in ("developer", "code_reviewer"):
            prompt = executor.capture(role, 1).prompt
            for entry in long_plan()["criteria"]:
                self.assertIn(f"   - Checked by: test: {entry['how']}", prompt)
            self.assertIn("end-of-path.py`: ", prompt)
            self.assertIn("- `src/module_68.py`: ", prompt)

    def test_a_filed_criterion_of_any_length_can_be_planned_and_is_given_whole(self) -> None:
        filed = words("filed", 2500)
        self.task.acceptance_criteria = f"- {filed}"
        self.task.labels = ("unclear",)
        self.store.save_task(self.task)
        executor, task = self.run_engine(self.planner(plan([criterion(filed, added=False)])))
        self.assertEqual(task.status, "done", task.blocked_reason)
        self.assertEqual(task.acceptance_criteria, f"- {filed}")
        for role in ("developer", "code_reviewer"):
            self.assertIn(f"1. {filed}\n   - Checked by", executor.capture(role, 1).prompt, role)

    def test_a_plan_over_the_limit_is_corrected_once_and_applied(self) -> None:
        executor, task = self.run_engine(
            self.planner(too_long_plan()),
            self.planner(plan([criterion("A blank title is refused")]), commits=False),
        )
        self.assertEqual(task.status, "done", task.blocked_reason)
        (retry,) = self.events("engine.output_contract_retry")
        self.assertEqual(retry.payload["reason"], "plan_too_long")
        size = str(plan_size(too_long_plan()))
        for text in (executor.capture("planner", 2).prompt, retry.payload["refusal"]):
            self.assertIn(f"{size} characters", text)
            self.assertIn(f"at most {MAX_PLAN_CHARS}", text)
        self.assertEqual(task.acceptance_criteria, "- A blank title is refused")
        self.assertEqual(list(task.frozen.files), [TEST_FILE])

    def test_a_plan_with_an_absolute_path_is_corrected_once_told_which_and_applied(self) -> None:
        entry = criterion("A blank title is refused")
        executor, task = self.run_engine(
            self.planner(plan([entry], [("/etc/x", "w")])), self.planner(plan([entry]), commits=False)
        )
        self.assertEqual(task.status, "done", task.blocked_reason)
        (retry,) = self.events("engine.output_contract_retry")
        self.assertEqual(retry.payload["reason"], "record_format")
        problem = "`expected_files` path '/etc/x' must be relative to the repository"
        self.assertIn(problem, retry.payload["refusal"])
        self.assertIn(retry.payload["refusal"], executor.capture("planner", 2).prompt)

    def test_a_second_plan_over_the_limit_blocks_with_both_numbers(self) -> None:
        executor, task = self.run_engine(
            self.planner(too_long_plan()), self.planner(too_long_plan(7), commits=False)
        )
        self.assertEqual(task.status, "blocked")
        self.assertEqual(executor.call_counts, {"planner": 2})
        self.assertIn(f"{plan_size(too_long_plan(7))} characters", task.blocked_reason)
        self.assertIn(f"at most {MAX_PLAN_CHARS}", task.blocked_reason)
        self.assertEqual(self.events("engine.plan_recorded"), [])
        self.assertIsNone(task.acceptance_criteria)


if __name__ == "__main__":
    unittest.main()
