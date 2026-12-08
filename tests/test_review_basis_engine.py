"""A review's cited commands are checked through the whole engine, retries included (review of sprint 66)."""

from __future__ import annotations

import json

from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.runner.base import AgentEvent
from foreman.store import ForemanStore

from engine_support import SEEDED_CRITERIA, OrchestratorTestCase, ScriptedNativeRunner
from test_step_records import GOOD_REPORT, fenced, native_developer

SUITE = "./venv/bin/python -m pytest tests -q"


def verdict(ran: list[str], tests: list[str] | None = None) -> dict:
    """An approving verdict citing ``ran``; it lists ``tests`` (``ran`` unless given) as the tests run."""

    return {
        "criteria": [{
            "criterion": SEEDED_CRITERIA, "status": "verified", "evidence": "ran the suite",
            "ran": ran, "read": [], "from_report": False,
        }],
        "tests": [{"command": c, "result": "passed", "detail": "12 tests"} for c in (ran if tests is None else tests)],
        "findings": [],
    }


class ReviewBasisThroughTheEngineTests(OrchestratorTestCase):
    def run_flow(self, *reviews: tuple[list[str], dict]):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, _, task = self.seed_project(store, repo_path=repo_path)

        def work(tree):
            self.write_text(tree / "feature.txt", "x\n")
            self.write_text(tree / "ready.txt", "ready\n")
            self.commit_all(tree, "feat: x")

        def review(commands, record):
            def handler(config):
                # A command is its text, or (text, exit code, failed): the
                # runner then records its exit, as both backends do (FOR-F59).
                events = []
                for number, command in enumerate(commands):
                    text, *ended = (command,) if isinstance(command, str) else command
                    events.append(AgentEvent("agent.command", payload={"command": text, "cwd": "/w", "id": f"c{number}"}))
                    if ended:
                        events.append(AgentEvent("agent.command_result", payload={
                            "id": f"c{number}", "exit_code": ended[0], "failed": ended[1]}))
                events.append(AgentEvent("agent.message", payload={
                    "text": "```foreman-record\n" + json.dumps(record) + "\n```\nAPPROVE", "phase": "result"}))
                # One session for every attempt: a retry resumes it.
                events.append(AgentEvent("agent.completed", payload={"session_id": "review-session"}))
                return tuple(events)
            return handler

        handlers = {1: native_developer(f"Did it.\n{fenced(GOOD_REPORT)}\nTASK_COMPLETE", work=work)}
        for index, (commands, record) in enumerate(reviews, start=2):
            handlers[index] = review(commands, record)
        runner = ScriptedNativeRunner(handlers)
        ForemanOrchestrator(
            store, roles=self.roles, workflows=self.workflows, agent_runners={"claude_code": runner}
        ).run_project(project.id)
        reviews_run = [r for r in store.list_runs(task_id=task.id) if r.role_id == "code_reviewer"]
        self.store, self.runner = store, runner
        return store.get_task(task.id), reviews_run

    def test_a_made_up_command_is_refused_on_the_retry_too(self) -> None:
        task, reviews = self.run_flow(([], verdict([SUITE])), ([], verdict([SUITE])))
        self.assertNotEqual(task.status, "done")
        self.assertEqual([r.outcome for r in reviews][:2], ["error", "error"])
        self.assertIn("which the review did not run", reviews[1].outcome_detail or "")

    def test_a_refused_review_is_done_again_with_the_reason_and_blocks_only_when_refused_again(self) -> None:
        # FOR-221: refused once, the review runs again with the guard's reason
        # in its prompt and may do the work; refused twice, the task waits for a person.
        task, reviews = self.run_flow(([], verdict([SUITE])), ([], verdict([SUITE])))
        self.assertEqual(len(reviews), 2)
        self.assertEqual(task.status, "blocked")
        retry_prompt = self.runner.capture(3).prompt
        self.assertIn("Foreman refused your review", retry_prompt)
        self.assertIn(f"criterion 1 cites `{SUITE}`, which the review did not run", retry_prompt)
        self.assertIn("Do the review again", retry_prompt)
        self.assertNotIn("Do not do more review work", retry_prompt)
        (retry,) = [e for e in self.store.list_events(task_id=task.id) if e.event_type == "engine.output_contract_retry"]
        self.assertEqual(retry.payload["reason"], "verdict_agreement")
        self.assertIn("which the review did not run", retry.payload["refusal"])

    def test_a_review_refused_for_running_no_tests_runs_them_on_the_retry_and_is_taken(self) -> None:
        read_only = verdict([], tests=[])
        read_only["criteria"][0].update(status="judgement", evidence="read the change")
        task, reviews = self.run_flow(([], read_only), ([SUITE], verdict([SUITE])))
        self.assertEqual([r.outcome for r in reviews], ["error", "approve"])
        self.assertIn("without running the tests that cover the change", reviews[0].outcome_detail)
        self.assertIn("without running the tests that cover the change", self.runner.capture(3).prompt)
        self.assertEqual(task.status, "done")

    def test_a_listed_test_command_that_did_not_run_is_refused(self) -> None:
        listed = verdict([], tests=[SUITE])
        listed["criteria"][0].update(status="judgement", evidence="read the change")
        task, reviews = self.run_flow((["ls"], listed), (["ls"], listed))
        self.assertEqual([r.outcome for r in reviews], ["error", "error"])
        self.assertIn(f"`tests` lists `{SUITE}`, which the review did not run", reviews[1].outcome_detail)
        self.assertEqual(task.status, "blocked")

    def test_a_listed_command_that_runs_no_tests_is_refused(self) -> None:
        listed = verdict([], tests=["ls"])
        listed["criteria"][0].update(status="judgement", evidence="read the change")
        task, reviews = self.run_flow((["ls"], listed), (["ls"], listed))
        self.assertEqual([r.outcome for r in reviews], ["error", "error"])
        self.assertIn("`ls` is not a command that runs tests", reviews[1].outcome_detail)
        self.assertEqual(task.status, "blocked")

    def test_a_listed_test_that_failed_is_refused(self) -> None:
        failed = verdict([SUITE])
        failed["tests"][0].update(result="failed", detail="2 of 12")
        task, reviews = self.run_flow(([SUITE], failed), ([SUITE], failed))
        self.assertEqual([r.outcome for r in reviews], ["error", "error"])
        self.assertIn(f"`{SUITE}` failed", reviews[1].outcome_detail)
        self.assertEqual(task.status, "blocked")

    def test_a_command_that_only_mentions_the_cited_one_does_not_count(self) -> None:
        task, reviews = self.run_flow(
            ([f"grep -rn '{SUITE}' docs/"], verdict([SUITE])), ([], verdict([SUITE]))
        )
        self.assertNotEqual(task.status, "done")

    def test_a_retry_may_cite_what_the_first_attempt_ran(self) -> None:
        not_listed = {"criteria": [], "tests": [], "findings": []}
        task, reviews = self.run_flow(([SUITE], not_listed), ([], verdict([SUITE])))
        self.assertEqual([r.outcome for r in reviews][:2], ["error", "approve"])
        self.assertEqual(task.status, "done")

    # FOR-F59: a test said to have passed is checked against its command's exit status.

    def test_a_test_listed_as_passed_whose_command_failed_is_refused(self) -> None:
        task, reviews = self.run_flow(([(SUITE, 1, True)], verdict([SUITE])), ([(SUITE, 1, True)], verdict([SUITE])))
        self.assertEqual([r.outcome for r in reviews], ["error", "error"])
        self.assertIn(f"`{SUITE}` is listed as passed, but it exited with status 1", reviews[1].outcome_detail)
        self.assertEqual(task.status, "blocked")

    def test_a_failure_then_a_pass_of_the_same_tests_is_taken(self) -> None:
        task, reviews = self.run_flow(([(SUITE, 1, True), (SUITE, 0, False)], verdict([SUITE])))
        self.assertEqual([r.outcome for r in reviews], ["approve"])
        self.assertEqual(task.status, "done")
        self.assertNotIn("no exit status confirms", reviews[0].outcome_detail or "")

    def test_a_pass_with_no_recorded_exit_is_taken_and_said(self) -> None:
        task, reviews = self.run_flow(([SUITE], verdict([SUITE])))
        self.assertEqual([r.outcome for r in reviews], ["approve"])
        self.assertIn("Test results that no exit status confirms", reviews[0].outcome_detail)
        self.assertIn("the runner recorded no exit status for it", reviews[0].outcome_detail)
        self.assertEqual(task.status, "done")

    def test_a_pass_piped_into_another_command_is_taken_and_said(self) -> None:
        piped = f"{SUITE} 2>&1 | tail -5"
        task, reviews = self.run_flow(([(piped, 0, False)], verdict([SUITE])))
        self.assertEqual([r.outcome for r in reviews], ["approve"])
        self.assertIn("piped into, or followed by, another command", reviews[0].outcome_detail)

