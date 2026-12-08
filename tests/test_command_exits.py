"""A command's exit status, recorded by each backend and read by the review guard (FOR-F59)."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from foreman.engine.verdict import (
    RanCommand,
    check_verdict,
    ran_commands,
    exit_of_test,
    unchecked_passes,
)
from foreman.runner.claude_code import ClaudeCodeRunner
from foreman.runner.codex import CodexRunner

SUITE = "./venv/bin/python -m pytest tests -q"


def _types(events) -> list[tuple[str, dict]]:
    return [(event.event_type, dict(event.payload)) for event in events]


class ClaudeCodeExitTests(unittest.TestCase):
    def parse(self, *lines: dict) -> list[tuple[str, dict]]:
        runner = ClaudeCodeRunner()
        shell: dict[str, bool] = {}
        events = []
        for line in lines:
            events.extend(
                runner._parse_stream_line(json.dumps(line), working_dir=Path("/w"), shell_commands=shell)
            )
        return _types(events)

    @staticmethod
    def bash(tool_id: str, command: str, **extra) -> dict:
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command, **extra}}]}}

    @staticmethod
    def result(tool_id: str, text: str, is_error: bool) -> dict:
        return {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": tool_id, "content": text, "is_error": is_error}]}}

    def test_a_failed_command_records_its_exit_code(self) -> None:
        events = self.parse(self.bash("t1", "pytest"), self.result("t1", "Exit code 1\n2 failed", True))
        self.assertEqual(events[0], ("agent.command", {"command": "pytest", "cwd": "/w", "id": "t1"}))
        self.assertIn(("agent.command_result", {"id": "t1", "exit_code": 1, "failed": True}), events)

    def test_a_command_without_error_exited_with_0(self) -> None:
        events = self.parse(self.bash("t1", "pytest"), self.result("t1", "3 passed", False))
        self.assertIn(("agent.command_result", {"id": "t1", "exit_code": 0, "failed": False}), events)

    def test_a_refused_command_failed_with_no_exit_code(self) -> None:
        events = self.parse(self.bash("t1", "pytest"), self.result("t1", "<tool_use_error>denied</tool_use_error>", True))
        self.assertIn(("agent.command_result", {"id": "t1", "exit_code": None, "failed": True}), events)

    def test_a_background_command_and_other_tools_record_no_exit(self) -> None:
        events = self.parse(
            self.bash("t1", "pytest", run_in_background=True),
            self.result("t1", "Command running in background with ID: b1", False),
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t2", "name": "Grep", "input": {"pattern": "x"}}]}},
            self.result("t2", "Exit code 1", True),
        )
        self.assertNotIn("agent.command_result", [kind for kind, _ in events])
        self.assertTrue(events[0][1]["background"])


class CodexExitTests(unittest.TestCase):
    def parse(self, method: str, item: dict) -> list[tuple[str, dict]]:
        runner = CodexRunner()
        return _types(runner._parse_item_event(method, item, message_buffers={}, working_dir=Path("/w")))

    def test_a_finished_command_records_its_exit_code(self) -> None:
        started = self.parse("item/started", {"id": "c1", "type": "commandExecution", "command": "pytest", "cwd": "/w"})
        self.assertEqual(started, [("agent.command", {"command": "pytest", "cwd": "/w", "id": "c1"})])
        done = self.parse("item/completed", {"id": "c1", "type": "commandExecution", "command": "pytest",
                                             "status": "failed", "exitCode": 2})
        self.assertEqual(done[0], ("agent.command_result", {"id": "c1", "exit_code": 2, "failed": True}))
        self.assertEqual(done[1][0], "agent.tool_use")
        ok = self.parse("item/completed", {"id": "c1", "type": "commandExecution", "status": "completed", "exitCode": 0})
        self.assertEqual(ok[0], ("agent.command_result", {"id": "c1", "exit_code": 0, "failed": False}))

    def test_a_declined_command_failed_and_one_with_no_status_is_not_said(self) -> None:
        declined = self.parse("item/completed", {"id": "c1", "type": "commandExecution", "status": "declined", "exitCode": None})
        self.assertEqual(declined[0][1], {"id": "c1", "exit_code": None, "failed": True})
        unknown = self.parse("item/completed", {"id": "c1", "type": "commandExecution"})
        self.assertEqual(unknown[0][1], {"id": "c1", "exit_code": None, "failed": None})


class GuardReadsTheExitTests(unittest.TestCase):
    def test_results_are_tied_to_their_commands_by_id(self) -> None:
        runs = ran_commands([
            ("agent.command", {"command": "a", "id": "1"}),
            ("agent.command", {"command": "b", "id": "2"}),
            ("agent.command_result", {"id": "2", "exit_code": 3, "failed": True}),
            ("agent.command", {"command": "c"}),
        ])
        self.assertEqual(runs, [RanCommand("a", id="1"), RanCommand("b", 3, True, "2"), RanCommand("c")])

    def test_which_lines_end_with_the_tests_status(self) -> None:
        def why(line: str) -> str:
            return exit_of_test(SUITE, [RanCommand(line, 0, False)])[1]

        for speaks in (SUITE, f"cd /w && {SUITE}", f"cd /w; {SUITE} 2>&1", f"timeout 600 {SUITE}"):
            self.assertEqual(why(speaks), "", speaks)
        for other in (f"{SUITE} | tail -3", f"{SUITE} || true", f"{SUITE}; echo done", f"{SUITE} &"):
            self.assertIn("piped into, or followed by", why(other), other)

    def test_a_passed_entry_is_refused_on_any_failed_exit_and_the_last_run_counts(self) -> None:
        fields = {"tests": [{"command": SUITE, "result": "passed"}, {"command": "pytest tests/x.py", "result": "passed"}]}
        failed = [RanCommand(SUITE, 1, True), RanCommand("pytest tests/x.py", 0, False)]
        problem = check_verdict("approve", fields, commands=failed, needs_tests=True)
        self.assertIn(f"`{SUITE}` is listed as passed, but it exited with status 1", problem or "")
        again = [*failed, RanCommand(SUITE, 0, False)]
        self.assertIsNone(check_verdict("approve", fields, commands=again, needs_tests=True))
        self.assertEqual(unchecked_passes(fields, again), [])

    def test_a_later_run_whose_exit_cannot_be_read_leaves_the_pass_unconfirmed_not_refused(self) -> None:
        """FOR-F81: the last run of the command decides, even when its exit cannot be read."""

        fields = {"tests": [{"command": "pytest tests -q", "result": "passed"}]}
        for later in (
            RanCommand("cd /w && pytest tests -q 2>&1 | tail -20", 0, False),
            RanCommand("pytest tests -q", None, None),  # in the background: no exit recorded
        ):
            for first in (RanCommand("pytest tests -q", 1, True), RanCommand("pytest tests -q", None, True)):
                runs = [first, later]
                self.assertIsNone(check_verdict("approve", fields, commands=runs, needs_tests=True), (first, later))
                notes = unchecked_passes(fields, runs)
                self.assertEqual(len(notes), 1, (first, later))
                self.assertTrue(notes[0].startswith("`pytest tests -q`: "), notes)

    def test_the_exact_line_decides_before_a_run_with_other_options(self) -> None:
        """FOR-F81: a run with other option flags is another command when the cited line itself ran."""

        cited = {"tests": [{"command": "pytest tests -q", "result": "passed"}]}
        runs = [RanCommand("pytest tests -q", 1, True), RanCommand("pytest tests -q --ignore=tests/test_db.py", 0, False)]
        problem = check_verdict("approve", cited, commands=runs, needs_tests=True)
        self.assertIn("`pytest tests -q` is listed as passed, but it exited with status 1", problem or "")

        one = {"tests": [{"command": "pytest tests/test_a.py -q", "result": "passed"}]}
        runs = [RanCommand("pytest tests/test_a.py -q", 0, False), RanCommand("pytest tests/test_a.py -q -x --pdb", 2, True)]
        self.assertIsNone(check_verdict("approve", one, commands=runs, needs_tests=True))
        self.assertEqual(unchecked_passes(one, runs), [])

        # With no exact run, a run with other options still stands for the command.
        flagged = [RanCommand("pytest tests -q -x", 1, True)]
        self.assertIn("exited with status 1", check_verdict("approve", cited, commands=flagged, needs_tests=True) or "")

    def test_a_failed_entry_or_a_deny_is_not_checked_against_the_exit(self) -> None:
        fields = {"tests": [{"command": SUITE, "result": "failed"}], "findings": [{"severity": "S2", "finding": "x"}]}
        self.assertIsNone(check_verdict("deny", fields, commands=[RanCommand(SUITE, 0, False)]))


if __name__ == "__main__":
    unittest.main()
