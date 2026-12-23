"""The one corrective retry of a malformed question or decision names the problem found (FOR-F331)."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from engine_support import DEV_REPORT, OrchestratorTestCase, ScriptedNativeRunner, ran_tests, reviewed
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.output_contract import NO_DECISION_LINE, refusal_told
from foreman.runner.base import AgentEvent
from foreman.store import ForemanStore

ONE_OPTION = "I need to ask.\n\n```foreman-record\n" + json.dumps(
    {
        "outcome": "ask",
        "question": "Which store holds it?",
        "options": ["SQLite"],
        "recommendation": {"option": 1, "why": "It is there."},
    }
) + "\n```\n"
ONE_OPTION_REFUSED = "The step's question is not usable: `options` needs at least 2 options, got 1"
FINISHED = f"Done.\n{DEV_REPORT}\nTASK_COMPLETE"


class RetryNamesTheProblemTests(OrchestratorTestCase):
    def _run(self, *, developer: list[str], reviewer: list[str]):
        """Run a task with these final messages, in order; its prompts and its one retry event."""

        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, _, task = self.seed_project(store, repo_path=repo_path)

        def says(text: str, session: str, *, commits: bool = False, tests: bool = False):
            def handler(config):
                if commits:
                    tree = Path(config.working_dir)
                    self.write_text(tree / "feature.txt", "x\n")
                    self.write_text(tree / "ready.txt", "ready\n")
                    self.commit_all(tree, "feat: slice")
                return (
                    *((ran_tests(),) if tests else ()),
                    AgentEvent("agent.message", payload={"text": text, "phase": "result"}),
                    AgentEvent("agent.completed", payload={"session_id": session}),
                )

            return handler

        answers = [says(text, "dev-1", commits=not i) for i, text in enumerate(developer)]
        answers += [says(text, "review-1", tests=True) for text in reviewer]
        runner = ScriptedNativeRunner(dict(enumerate(answers, start=1)))
        ForemanOrchestrator(
            store, roles=self.roles, workflows=self.workflows, agent_runners={"claude_code": runner}
        ).run_project(project.id)
        (retry,) = [
            e for e in store.list_events(task_id=task.id) if e.event_type == "engine.output_contract_retry"
        ]
        self.assertEqual(store.get_task(task.id).status, "done")
        return [capture.prompt for capture in runner.captures], retry.payload

    def test_a_question_with_one_option_only(self) -> None:
        prompts, retry = self._run(developer=[ONE_OPTION, FINISHED], reviewer=[reviewed("APPROVE")])

        self.assertEqual((retry["reason"], retry.get("refusal")), ("question_format", ONE_OPTION_REFUSED))
        self.assertIn(ONE_OPTION_REFUSED, prompts[1])
        # The form is still repeated, for the question to be asked again.
        self.assertIn('"outcome": "ask"', prompts[1])

    def _review_retry(self, first_answer: str) -> tuple[str, dict]:
        prompts, retry = self._run(developer=[FINISHED], reviewer=[first_answer, reviewed("APPROVE")])
        self.assertEqual(retry["reason"], "decision_format")
        self.assertIn("exactly one of:\nAPPROVE\n", prompts[2])
        return prompts[2], retry

    def test_an_unclear_decision(self) -> None:
        prompt, retry = self._review_retry(reviewed("DENY: no tests\nAPPROVE"))

        refusal = "Ambiguous decision: found APPROVE, DENY. Return exactly one verdict."
        self.assertEqual(retry.get("refusal"), refusal)
        self.assertIn(refusal, prompt)

    def test_a_verdict_the_role_does_not_declare(self) -> None:
        prompt, retry = self._review_retry(reviewed("ESCALATE: too large for me"))

        # The verdicts it may write, and not `ask`, which is no decision line.
        refusal = "Decision ESCALATE is not valid for this role; expected one of APPROVE, DENY, STEER."
        self.assertEqual(retry.get("refusal"), refusal)
        self.assertIn(refusal, prompt)

    def test_no_decision_line_is_said_in_a_sentence_without_the_message(self) -> None:
        message = "The change is good.\nIt reads well and I have nothing to add."
        prompt, retry = self._review_retry(message)

        self.assertEqual(retry.get("refusal"), NO_DECISION_LINE)
        self.assertIn(NO_DECISION_LINE, prompt)
        self.assertNotIn("nothing to add", prompt)


class RefusalToldTests(unittest.TestCase):
    def test_a_message_that_only_opens_like_a_problem_is_not_repeated(self) -> None:
        for message in (
            "Reviewer returned no decision.",
            "Ambiguous decision: I cannot tell.\nA long message.",
            "Ambiguous decision: found APPROVE, DENY. Return exactly one verdict.\nA long message.",
        ):
            with self.subTest(message):
                self.assertEqual(refusal_told("decision_format", message), NO_DECISION_LINE)

    def test_a_reason_whose_correction_says_it_all_has_no_refusal(self) -> None:
        self.assertIsNone(refusal_told("missing_completion_marker", "Missing completion marker `X`."))
        self.assertIsNone(refusal_told("approved_unread", "APPROVE"))


if __name__ == "__main__":
    unittest.main()
