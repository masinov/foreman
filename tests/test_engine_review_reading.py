"""A reviewer's approval of a change it was shown only part of."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unittest

from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.runner.base import AgentEvent, AgentRunConfig
from foreman.store import ForemanStore

from engine_support import DEV_REPORT, reviewed, OrchestratorTestCase, ScriptedNativeRunner


def _approve(*reads: str, session: str = "review-1") -> tuple[AgentEvent, ...]:
    """An approval that ran no command (one would count as reading) and lists no tests."""

    opened = tuple(
        AgentEvent("agent.file_change", payload={"tool": "Read", "path": path}) for path in reads
    )
    return (
        *opened,
        AgentEvent("agent.message", payload={"text": reviewed("APPROVE", tests=[]), "phase": "result"}),
        AgentEvent("agent.completed", payload={"session_id": session}),
    )


def _answer(text: str, *before: AgentEvent) -> tuple[AgentEvent, ...]:
    """A review that did ``before`` and ended with ``text``, in the session ``_approve`` answers in."""

    return (
        *before,
        AgentEvent("agent.message", payload={"text": text, "phase": "result"}),
        AgentEvent("agent.completed", payload={"session_id": "review-1"}),
    )


def _cites(command: str) -> str:
    """An approval whose one criterion cites ``command`` as run."""

    return reviewed("APPROVE", tests=[]).replace('"ran": []', f'"ran": ["{command}"]').replace(
        '"status": "judgement"', '"status": "verified"'
    )


_READ = AgentEvent("agent.file_change", payload={"tool": "Read", "path": "feature.txt"})
_COMMAND = AgentEvent("agent.command", payload={"command": "git diff main -- feature.txt ready.txt"})


class ReviewReadingTests(OrchestratorTestCase):
    """The reading guard, for a reviewer that may approve without running tests.

    The shipped code reviewer must run the change's tests (FOR-221), and a
    command counts as reading, so these use it with ``approve_needs_tests``
    off, as a project's own reviewer may have it.
    """

    def setUp(self) -> None:
        super().setUp()
        reviewer = self.roles["code_reviewer"]
        output = replace(reviewer.completion.output, approve_needs_tests=False)
        self.roles = {
            **self.roles,
            "code_reviewer": replace(reviewer, completion=replace(reviewer.completion, output=output)),
        }

    def _run(self, reviews: list, *, cap: int = 400):
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, _, task = self.seed_project(store, repo_path=repo_path)
        project.settings["review_diff_max_chars"] = cap
        store.save_project(project)
        prompts: list[str] = []

        def developer(config: AgentRunConfig):
            work = Path(config.working_dir)
            # A change far longer than the reviewer is shown.
            self.write_text(work / "feature.txt", "line of the change\n" * 400)
            self.write_text(work / "ready.txt", "ready\n")
            self.commit_all(work, "feat: a long change")
            return (
                AgentEvent("agent.message", payload={"text": "Done.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "assistant"}),
                AgentEvent("agent.completed", payload={"session_id": "dev-1"}),
            )

        def review(events):
            def handler(config: AgentRunConfig):
                prompts.append(config.prompt)
                return events

            return handler

        handlers = {1: developer}
        for index, events in enumerate(reviews, start=2):
            handlers[index] = review(events)
        runner = ScriptedNativeRunner(handlers)
        ForemanOrchestrator(
            store, roles=self.roles, workflows=self.workflows, agent_runners={"claude_code": runner}
        ).run_project(project.id)
        return store, store.get_task(task.id), prompts, runner

    def test_an_unread_approval_of_a_cut_diff_is_sent_back_and_a_read_one_is_taken(self) -> None:
        store, task, prompts, runner = self._run([_approve(), _approve("feature.txt")])

        self.assertEqual(task.status, "done")
        self.assertEqual(runner.call_count, 3)
        self.assertRegex(prompts[0], r"\[\.\.\.truncated \d+ chars")
        self.assertIn("you opened no file", prompts[1])
        retries = [
            e for e in store.list_events(task_id=task.id)
            if e.event_type == "engine.output_contract_retry"
        ]
        self.assertEqual([e.payload["reason"] for e in retries], ["approved_unread"])

    def test_two_unread_approvals_stop_the_task_for_a_person(self) -> None:
        store, task, _, runner = self._run([_approve(), _approve()])

        self.assertEqual(runner.call_count, 3)
        self.assertEqual(task.status, "blocked")
        self.assertIn("approved a change it had not read", task.blocked_reason)
        self.assertIn("also after being asked to", task.blocked_reason)
        review_runs = [r for r in store.list_runs(task_id=task.id) if r.workflow_step == "review"]
        self.assertEqual(sorted(r.outcome for r in review_runs), ["approve", "error"])
        self.assertFalse(
            [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"]
        )

    def _retry_reasons(self, store, task) -> list[str]:
        return [
            e.payload["reason"] for e in store.list_events(task_id=task.id)
            if e.event_type == "engine.output_contract_retry"
        ]

    def test_a_verdict_sent_back_for_a_shortened_command_keeps_what_its_review_read(self) -> None:
        """FOR-F246: the retry resumes the review, corrects the record and opens nothing."""

        store, task, prompts, runner = self._run([
            _answer(_cites("git diff main ..."), _COMMAND),
            _answer(_cites(_COMMAND.payload["command"])),
        ])

        self.assertRegex(prompts[0], r"\[\.\.\.truncated \d+ chars")
        self.assertEqual(self._retry_reasons(store, task), ["verdict_agreement"])
        self.assertEqual((task.status, task.blocked_reason), ("done", None))
        self.assertEqual(runner.call_count, 3)

    def test_an_answer_sent_back_for_its_form_keeps_what_its_review_read(self) -> None:
        for reason, malformed in (
            ("record_format", "The change is good.\nAPPROVE"),
            ("decision_format", "The change is good."),
        ):
            with self.subTest(reason):
                store, task, _, _ = self._run([_answer(malformed, _READ), _approve()])
                self.assertEqual(self._retry_reasons(store, task), [reason])
                self.assertEqual((task.status, task.blocked_reason), ("done", None))

    def test_an_approval_neither_answer_read_for_is_stopped_and_not_said_to_have_been_asked(self) -> None:
        store, task, _, runner = self._run([_answer("The change is good.\nAPPROVE"), _approve()])

        self.assertEqual(self._retry_reasons(store, task), ["record_format"])
        self.assertEqual(runner.call_count, 3)
        self.assertEqual(task.status, "blocked")
        self.assertIn("approved a change it had not read", task.blocked_reason)
        self.assertIn("sent back for another reason", task.blocked_reason)
        self.assertNotIn("after being asked to", task.blocked_reason)

    def test_what_another_session_read_does_not_count(self) -> None:
        """The backend refused the resume: the approval comes from a session that read nothing."""

        store, task, _, _ = self._run(
            [_answer("The change is good.\nAPPROVE", _READ), _approve(session="review-2")]
        )

        self.assertEqual(self._retry_reasons(store, task), ["record_format"])
        self.assertEqual(task.status, "blocked")
        self.assertIn("approved a change it had not read", task.blocked_reason)

    def test_a_search_counts_as_reading(self) -> None:
        searched = (
            AgentEvent("agent.tool_use", payload={"tool": "Grep", "input": {"pattern": "change"}}),
            *_approve(),
        )
        _, task, _, runner = self._run([searched])

        self.assertEqual(task.status, "done")
        self.assertEqual(runner.call_count, 2)

    def test_a_diff_shown_whole_can_be_approved_as_read(self) -> None:
        _, task, prompts, runner = self._run([_approve()], cap=200000)

        self.assertNotRegex(prompts[0], r"\[\.\.\.truncated \d+ chars")
        self.assertEqual(task.status, "done")
        self.assertEqual(runner.call_count, 2)


if __name__ == "__main__":
    unittest.main()
