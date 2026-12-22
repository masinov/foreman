"""The agy (Antigravity CLI) backend: its command, its rules, its events (docs/adr/new-agy-backend.md).

The stream lines below are agy 1.5.27's own, recorded on 2026-12-15 in print
mode with ``--output-format stream-json``; only the paths are made neutral.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import textwrap
import unittest

from foreman.definitions.roles import RoleLoadError, load_role_text
from foreman.domain.sandbox import SandboxPolicy
from foreman.domain.step_reads import reads_before_first_change
from foreman.engine.prompts import backend_loads_agents_md
from foreman.runner import AgentRunConfig, AgyRunner, InfrastructureError, PreflightError
from foreman.runner.agy import run_settings, spent_window_reset
from foreman.runner.base import _UNKNOWN_SESSION_PATTERN, QuotaExhaustedError

WORK = "/work/repo"
CONVERSATION = "8e1bc2a2-e137-49dc-857d-76bc163aad0b"


def _step(index: int, state: str, kind: str, **extra: object) -> dict[str, object]:
    return {
        "event": "step_update",
        "step_update": {"conversation_id": CONVERSATION, "step_index": index, "state": state, "step_type": kind, **extra},
    }


def _usage(total: int) -> dict[str, int]:
    return {"input_tokens": total - 10, "output_tokens": 10, "thinking_tokens": 5, "cache_read_tokens": 0, "total_tokens": total}


INIT = {
    "event": "init",
    "conversation_id": CONVERSATION,
    "init": {"model": "gemini-4-neon-low", "cwd": WORK, "tools": ["run_command", "write_file"], "permission_mode": "request-review"},
}
#: A turn that writes b.txt, runs ``ls`` and says what it printed.
WRITE_AND_RUN = [
    INIT,
    _step(0, "DONE", "user_input"),
    _step(1, "DONE", "agent_response", duration_seconds=4.0, usage=_usage(10209)),
    _step(2, "ACTIVE", "tool", tool_name="write_file", tool_info={"name": "write_file", "parameters": {"Path": f"{WORK}/b.txt"}}),
    _step(2, "DONE", "tool", tool_name="write_file", duration_seconds=0.2, tool_info={"name": "write_file", "parameters": {"Path": f"{WORK}/b.txt"}}),
    _step(3, "DONE", "agent_response", duration_seconds=3.3, usage=_usage(2520)),
    _step(4, "ACTIVE", "tool", tool_name="run_command", tool_info={"name": "run_command", "parameters": {"CommandLine": "ls"}}),
    _step(4, "DONE", "tool", tool_name="run_command", duration_seconds=0.5, tool_info={
        "name": "run_command", "parameters": {"CommandLine": "ls"},
        "output": "Command exited with code 0.\n\nCommand output:\na.txt  b.txt\r\n",
    }),
    _step(5, "ACTIVE", "agent_response", text_delta="Created b.txt.\n\n"),
    _step(5, "ACTIVE", "agent_response", text_delta="`ls` printed a.txt and b.txt.\n"),
    _step(5, "DONE", "agent_response", text_delta='FOREMAN_SIGNAL: {"type":"progress","message":"halfway"}\n', duration_seconds=3.3, usage=_usage(2248)),
    {"event": "result", "result": {
        "conversation_id": CONVERSATION, "status": "SUCCESS",
        "response": "Created b.txt.\n\n`ls` printed a.txt and b.txt.\n", "duration_seconds": 10.95, "num_turns": 1,
        "usage": _usage(14977),
    }},
]
#: A write refused by a deny rule, then a command that ran.
DENIED_WRITE = [
    INIT,
    _step(1, "DONE", "agent_response", usage=_usage(9000)),
    _step(2, "ACTIVE", "tool", tool_name="write_file", tool_info={"name": "write_file", "parameters": {"Path": f"{WORK}/d.txt"}}),
    _step(2, "ERROR", "tool", tool_name="write_file", tool_info={
        "name": "write_file", "parameters": {"Path": f"{WORK}/d.txt"},
        "error": {"type": "TOOL_ERROR", "message": "permission check failed for write_file: Permission denied. Matches user-configured deny rule."},
    }),
    _step(3, "ERROR", "tool", tool_name="run_command", tool_info={
        "name": "run_command", "parameters": {"CommandLine": "rm -rf build"},
        "error": {"type": "TOOL_ERROR", "message": "permission check failed for unsandboxed \"rm -rf build\": user denied permission"},
    }),
    _step(4, "DONE", "agent_response", text_delta="The write was refused.\n", usage=_usage(1000)),
    {"event": "result", "result": {"conversation_id": CONVERSATION, "status": "SUCCESS", "response": "The write was refused.\n", "duration_seconds": 10.4, "usage": _usage(10000)}},
]
#: A second turn of the same conversation: the result counts both turns.
RESUMED = [
    INIT,
    _step(7, "DONE", "agent_response", text_delta="yes\n", usage=_usage(10813)),
    {"event": "result", "result": {"conversation_id": CONVERSATION, "status": "SUCCESS", "response": "yes\n", "duration_seconds": 20.9, "num_turns": 2, "usage": _usage(25228)}},
]
UNKNOWN_CONVERSATION = [
    {"event": "result", "result": {
        "conversation_id": "00000000-0000-0000-0000-000000000000", "status": "ERROR", "response": "",
        "error": 'conversation "00000000-0000-0000-0000-000000000000" not found', "duration_seconds": 0.0001,
        "num_turns": 0, "usage": _usage(0), "finished_reason": "error",
    }},
]


def _failed(error: str) -> list[dict[str, object]]:
    return [INIT, {"event": "result", "result": {"conversation_id": CONVERSATION, "status": "ERROR", "response": "", "error": error, "usage": _usage(0)}}]


USAGE = {
    "groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.98, "reset_time": "2026-12-22T00:10:18Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.0, "reset_time": "2026-12-15T15:02:41Z"},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "claude-weekly", "window": "weekly", "remaining_fraction": 1.0},
            {"id": "claude-5h", "window": "5h", "remaining_fraction": 1.0},
        ]},
    ]
}


class _Input:
    def __init__(self) -> None:
        self.text = ""
        self.closed = False

    def write(self, text: str) -> None:
        self.text += text

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _Output:
    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)

    def readline(self) -> str:
        return self._lines.pop(0) if self._lines else ""


class _Errors:
    def __init__(self, text: str) -> None:
        self.text = text

    def read(self) -> str:
        return self.text


class _Process:
    def __init__(self, lines: list[str], *, stderr: str = "", returncode: int | None = None) -> None:
        self.stdin = _Input()
        self.stdout = _Output(lines)
        self.stderr = _Errors(stderr)
        self.returncode = returncode
        self.pid = 4242

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        if self.returncode is None:
            self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


class _Popen:
    def __init__(self, process: _Process) -> None:
        self.process = process
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def __call__(self, command: list[str], **kwargs: object) -> _Process:
        self.calls.append((list(command), kwargs))
        return self.process


def _config(**changes: object) -> AgentRunConfig:
    values: dict[str, object] = dict(
        backend="agy",
        model="gemini-4-neon-low",
        prompt="Implement the task.",
        working_dir=Path(WORK),
        session_id=None,
        permission_mode="bypassPermissions",
        timeout_seconds=600,
    )
    values.update(changes)
    return AgentRunConfig(**values)  # type: ignore[arg-type]


def _runner(lines: list[dict[str, object]], *, stderr: str = "", returncode: int | None = None, usage=None):
    process = _Process([json.dumps(line) + "\n" for line in lines], stderr=stderr, returncode=returncode)
    popen = _Popen(process)
    runner = AgyRunner(popen_factory=popen, which=lambda _: "/usr/bin/agy", usage_reader=lambda: usage, tick_seconds=0.01)
    return runner, popen, process


def _events(runner: AgyRunner, config: AgentRunConfig) -> list[tuple[str, dict[str, object]]]:
    return [(event.event_type, event.payload) for event in runner.run(config)]


class AgyCommandTests(unittest.TestCase):
    def test_the_prompt_goes_on_standard_input_and_the_rules_with_the_run(self) -> None:
        runner, popen, process = _runner(WRITE_AND_RUN)
        _events(runner, _config(session_id=CONVERSATION, extra_flags={"effort": "high"}))

        command = popen.calls[0][0]
        self.assertEqual(command[:7], ["agy", "-p=", "--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands"])
        self.assertIn("--conversation", command)
        self.assertEqual(command[command.index("--conversation") + 1], CONVERSATION)
        self.assertEqual(command[command.index("--model") + 1], "gemini-4-neon-low")
        self.assertEqual(command[command.index("--effort") + 1], "high")
        self.assertNotIn("Implement the task.", " ".join(command))
        settings = json.loads(command[command.index("--settings") + 1])
        self.assertEqual((settings["agentMode"], settings["toolPermission"]), ("", "request-review"))
        self.assertEqual(json.loads(process.stdin.text), {"event": "user", "message": {"content": "Implement the task."}})
        self.assertTrue(process.stdin.closed)
        self.assertNotIn("--dangerously-skip-permissions", command)
        self.assertNotIn("--sandbox", command)

    def test_only_agys_own_harmless_flags_are_passed(self) -> None:
        flags = {"mode": "auto", "dangerously_skip_permissions": True, "settings": "{}", "sandbox": True, "verbose": True, "effort": "low"}
        runner, popen, _ = _runner(WRITE_AND_RUN)
        _events(runner, _config(extra_flags=flags))
        command = popen.calls[0][0]
        for option in ("--mode", "--dangerously-skip-permissions", "--sandbox", "--verbose"):
            self.assertNotIn(option, command)
        self.assertEqual(command.count("--settings"), 1)
        self.assertEqual(command[command.index("--effort") + 1], "low")


class AgyRulesTests(unittest.TestCase):
    def test_a_developer_runs_commands_and_fetches_pages_and_never_a_browser_or_mcp(self) -> None:
        rules = run_settings(_config())["permissions"]
        self.assertEqual(rules["allow"], ["command(*)", "write_file(*)", "read_url(*)"])
        self.assertEqual(sorted(rules["deny"]), ["download_url(*)", "execute_url(*)", "mcp(*)"])

    def test_a_reviewer_without_edit_tools_edits_nothing_and_fetches_nothing(self) -> None:
        config = _config(
            allowed_tools=("Read", "Grep", "Glob", "Bash", "WebSearch"),
            disallowed_tools=("Write", "Edit", "NotebookEdit"),
        )
        rules = run_settings(config)["permissions"]
        self.assertIn("command(*)", rules["allow"])
        self.assertIn("write_file(*)", rules["deny"])
        self.assertIn("read_url(*)", rules["deny"])
        self.assertNotIn("read_file(*)", rules["deny"])

    def test_without_bash_or_in_plan_mode_no_command_runs(self) -> None:
        self.assertIn("command(*)", run_settings(_config(disallowed_tools=("Bash",)))["permissions"]["deny"])
        planning = run_settings(_config(permission_mode="plan"))["permissions"]
        self.assertIn("command(*)", planning["deny"])
        self.assertIn("write_file(*)", planning["deny"])
        asked = run_settings(_config(permission_mode="default"))["permissions"]
        # Neither allowed nor denied: agy asks, and print mode refuses.
        self.assertNotIn("command(*)", asked["allow"] + asked["deny"])
        self.assertNotIn("write_file(*)", asked["allow"] + asked["deny"])

    def test_without_read_no_file_is_read_and_mcp_opens_only_on_the_roles_word(self) -> None:
        self.assertIn("read_file(*)", run_settings(_config(disallowed_tools=("Read",)))["permissions"]["deny"])
        opened = run_settings(_config(extra_flags={"strict_mcp_config": False}))["permissions"]
        self.assertNotIn("mcp(*)", opened["deny"])

    def test_a_step_agy_cannot_keep_to_its_limits_is_refused_before_agy_starts(self) -> None:
        cases = {
            "sandbox": _config(sandbox=SandboxPolicy()),
            "no tools": _config(no_tools=True),
            "searching the web": _config(disallowed_tools=("WebSearch",)),
        }
        for words, config in cases.items():
            runner, popen, _ = _runner(WRITE_AND_RUN)
            with self.subTest(words), self.assertRaisesRegex(PreflightError, words):
                list(runner.run(config))
            self.assertEqual(popen.calls, [])


class AgyEventTests(unittest.TestCase):
    def test_a_turn_becomes_foremans_events(self) -> None:
        runner, _, _ = _runner(WRITE_AND_RUN)
        events = _events(runner, _config())
        kinds = [kind for kind, _ in events]

        self.assertEqual(kinds[0], "agent.started")
        self.assertIn(("agent.session", {"session_id": CONVERSATION}), events)
        self.assertIn(("agent.file_change", {"tool": "agy.write_file", "path": f"{WORK}/b.txt"}), events)
        self.assertIn(("agent.command", {"command": "ls", "cwd": WORK, "id": "step-4"}), events)
        self.assertIn(("agent.command_result", {"id": "step-4", "exit_code": 0, "failed": False}), events)
        messages = [payload["text"] for kind, payload in events if kind == "agent.message" and payload["phase"] == "assistant"]
        self.assertEqual(messages, ["Created b.txt.\n\n`ls` printed a.txt and b.txt."])
        # The signal is read once, from the message, not again from the result's copy of it.
        self.assertEqual(kinds.count("signal.progress"), 1)
        self.assertEqual(events[-1], ("agent.completed", {"session_id": CONVERSATION, "cost_usd": 0.0, "duration_ms": 10950, "token_count": 14977}))
        # Text fragments are progress: the message is kept whole, not each piece.
        raw = [payload["line"] for kind, payload in events if kind == "agent.raw_output"]
        self.assertFalse(any('"text_delta": "Created b.txt' in line for line in raw))

    def test_a_refused_write_changes_no_file_and_a_refused_command_did_not_run(self) -> None:
        runner, _, _ = _runner(DENIED_WRITE)
        events = _events(runner, _config())
        kinds = [kind for kind, _ in events]

        self.assertNotIn("agent.file_change", kinds)
        self.assertIn(("agent.command_result", {"id": "step-3", "exit_code": None, "failed": True}), events)
        self.assertIn(("agent.command", {"command": "rm -rf build", "cwd": WORK, "id": "step-3"}), events)
        errors = [payload for kind, payload in events if kind == "agent.tool_result" and payload["is_error"]]
        self.assertEqual(len(errors), 2)

    def test_a_resumed_turn_counts_its_own_tokens_not_the_conversations(self) -> None:
        runner, _, _ = _runner(RESUMED)
        events = _events(runner, _config(session_id=CONVERSATION))
        self.assertEqual(events[-1][1]["token_count"], 10813)

    def test_a_conversation_agy_does_not_know_is_started_afresh_by_the_retry(self) -> None:
        runner, _, _ = _runner(UNKNOWN_CONVERSATION, stderr='error: conversation "0000" not found\n', returncode=1)
        with self.assertRaises(InfrastructureError) as raised:
            list(runner.run(_config(session_id="00000000-0000-0000-0000-000000000000")))
        self.assertRegex(str(raised.exception), _UNKNOWN_SESSION_PATTERN)

    def test_a_spent_window_pauses_until_agy_says_it_resets(self) -> None:
        runner, _, _ = _runner(_failed("The request failed."), usage=USAGE)
        with self.assertRaises(QuotaExhaustedError) as raised:
            list(runner.run(_config()))
        self.assertEqual(raised.exception.retry_after, "2026-12-15T15:02:41Z")
        self.assertEqual(raised.exception.payload["session_id"], CONVERSATION)

    def test_a_quota_error_names_its_own_reset_when_the_usage_does_not_show_it(self) -> None:
        """FOR-F225: ``agy usage`` lagged behind the refusal, and the engine waited a guessed time."""

        now = datetime(2026, 12, 15, 22, 52, 16, tzinfo=timezone.utc)
        for said, until in (
            ("Resets in 3h1m0s.", "2026-12-16T01:53:16Z"),
            ("Resets in 8m3s.", "2026-12-15T23:00:19Z"),
            ("It resets in 1d 2h.", "2026-12-17T00:52:16Z"),
            ("Try again later.", None),
        ):
            for usage in (None, {"groups": []}):
                runner, _, _ = _runner(_failed(f"Individual quota reached. {said}"), usage=usage)
                runner._utc_now = lambda: now
                with self.subTest(said), self.assertRaises(QuotaExhaustedError) as raised:
                    list(runner.run(_config()))
                self.assertEqual(raised.exception.retry_after, until)

    def test_a_failure_on_a_model_whose_window_is_not_spent_is_the_steps_error(self) -> None:
        runner, _, _ = _runner(_failed("The request failed."), usage=USAGE)
        events = _events(runner, _config(model="claude-opus-5-5-high"))
        self.assertEqual(events[-1][0], "agent.error")
        self.assertEqual(events[-1][1]["error"], "The request failed.")

    def test_not_signed_in_and_an_unknown_model_stop_before_the_task_is_failed(self) -> None:
        for error, words in (("authentication required", "agy login"), ("unknown model gemini-9", "check-agy")):
            runner, _, _ = _runner(_failed(error), usage=None)
            with self.subTest(error), self.assertRaisesRegex(PreflightError, words):
                list(runner.run(_config()))

    def test_a_stream_without_a_result_is_an_infrastructure_failure(self) -> None:
        runner, _, _ = _runner([INIT], stderr="panic: lost\n", returncode=2)
        with self.assertRaisesRegex(InfrastructureError, "panic: lost"):
            list(runner.run(_config()))

    def test_a_run_past_its_time_limit_is_killed(self) -> None:
        ticks = iter([0.0, 0.0, 999.0, 999.0, 999.0, 999.0])
        process = _Process([json.dumps(line) + "\n" for line in WRITE_AND_RUN])
        runner = AgyRunner(popen_factory=_Popen(process), which=lambda _: "agy", clock=lambda: next(ticks, 999.0), tick_seconds=0.01)
        events = [event.event_type for event in runner.run(_config(timeout_seconds=60))]
        self.assertEqual(events[-1], "agent.killed")
        self.assertNotIn("agent.completed", events)


class AgyQuestionsTests(unittest.TestCase):
    def _answers(self, answers: dict[str, tuple[int, str]]):
        asked: list[list[str]] = []

        def query(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            asked.append(command)
            returncode, stdout = answers[command[1]]
            return subprocess.CompletedProcess(command, returncode, stdout, "")

        return AgyRunner(which=lambda _: "agy", query=query), asked

    def test_models_are_listed_only_when_agy_is_signed_in(self) -> None:
        runner, _ = self._answers({"login": (1, "Not signed in.")})
        with self.assertRaisesRegex(PreflightError, "agy login"):
            runner.available_models()
        listing = "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\nclaude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
        runner, asked = self._answers({"login": (0, "Signed in."), "models": (0, listing)})
        self.assertEqual(runner.available_models(), ["gemini-4-neon-high", "claude-opus-5-5-high"])
        self.assertEqual([command[1:] for command in asked], [["login", "--status"], ["models"]])

    def test_usage_is_read_from_agys_json(self) -> None:
        reply = json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": USAGE}})
        runner, _ = self._answers({"usage": (0, reply)})
        self.assertEqual(runner.read_usage(), USAGE)

    def test_a_spent_window_is_the_one_of_the_models_group(self) -> None:
        self.assertEqual(spent_window_reset(USAGE, "gemini-4-neon-high"), (True, "2026-12-15T15:02:41Z"))
        self.assertEqual(spent_window_reset(USAGE, "claude-opus-5-5-high"), (False, None))
        self.assertEqual(spent_window_reset(USAGE, None), (True, "2026-12-15T15:02:41Z"))
        self.assertEqual(spent_window_reset(None, "gemini-4-neon-high"), (False, None))


class AgyAroundTheRunnerTests(unittest.TestCase):
    ROLE = textwrap.dedent(
        """
        [role]
        id = "worker"
        name = "Worker"
        description = "A role on agy"

        [agent]
        backend = "agy"
        model = "gemini-4-neon-high"
        session_persistence = true
        permission_mode = "bypassPermissions"
        {scope}

        [agent.tools]
        {tools}

        [prompt]
        template = "Hello {{task_title}}"

        [completion]
        marker = "TASK_COMPLETE"
        timeout_minutes = 5
        max_cost_usd = 1.0
        """
    )

    def _role(self, *, scope: str = "", tools: str = "allowed = []\ndisallowed = []"):
        return load_role_text(self.ROLE.format(scope=scope, tools=tools).strip(), "worker.toml")

    def test_a_role_on_agy_loads_with_the_tools_agy_knows(self) -> None:
        self.assertEqual(self._role().agent.backend, "agy")
        self._role(tools='allowed = ["Read", "Grep", "Glob", "Bash", "WebSearch"]\ndisallowed = ["Write", "Edit"]')
        with self.assertRaisesRegex(RoleLoadError, "unknown tool"):
            self._role(tools='allowed = ["Task", "WebSearch"]\ndisallowed = []')

    def test_a_role_agy_cannot_keep_is_refused_when_it_is_loaded(self) -> None:
        with self.assertRaisesRegex(RoleLoadError, "sandbox"):
            self._role(scope='run_scope = "sandbox"')
        with self.assertRaisesRegex(RoleLoadError, "no tools"):
            self._role(tools="none = true\nallowed = []\ndisallowed = []")
        with self.assertRaisesRegex(RoleLoadError, "WebSearch"):
            self._role(tools='allowed = ["Read", "Bash"]\ndisallowed = []')
        with self.assertRaisesRegex(RoleLoadError, "WebSearch"):
            self._role(tools='allowed = []\ndisallowed = ["WebSearch"]')

    def test_agy_reads_agents_md_by_itself(self) -> None:
        self.assertTrue(backend_loads_agents_md(WORK, "agy"))

    def test_agys_reading_tools_count_as_reads_and_its_command_tool_is_not_counted_twice(self) -> None:
        events = [
            ("agent.tool_use", {"tool": "view_file", "input": {}}),
            ("agent.tool_use", {"tool": "read_file", "input": {}}),
            ("agent.tool_use", {"tool": "grep_search", "input": {}}),
            ("agent.command", {"command": "git log -3"}),
            ("agent.tool_use", {"tool": "run_command", "input": {"CommandLine": "git log -3"}}),
            ("agent.file_change", {"tool": "agy.write_file", "path": "b.txt"}),
        ]
        reads = reads_before_first_change(events)
        self.assertEqual((reads.reads, reads.edited), (4, True))

    def test_an_edit_step_named_by_its_kind_is_a_file_change(self) -> None:
        lines = [
            INIT,
            _step(2, "DONE", "tool", tool_name="edit_file", tool_info={"name": "edit_file", "parameters": {"Path": f"{WORK}/docs/a.md"}}),
            {"event": "result", "result": {"conversation_id": CONVERSATION, "status": "SUCCESS", "response": "done\n", "usage": _usage(10)}},
        ]
        runner, _, _ = _runner(lines)
        events = _events(runner, _config())
        self.assertIn(("agent.file_change", {"tool": "agy.edit_file", "path": f"{WORK}/docs/a.md"}), events)


if __name__ == "__main__":
    unittest.main()
