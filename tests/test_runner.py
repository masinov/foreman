"""Tests for the Foreman runner module."""

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

from foreman.runner.base import (
    AgentEvent,
    AgentRunConfig,
    InfrastructureError,
    PreflightError,
    run_with_retry,
)
from foreman.runner.claude_code import ClaudeCodeRunner
from foreman.runner.signals import extract_signal_events


class SignalParsingTests(unittest.TestCase):
    """Tests for signal parsing utilities."""

    def test_extract_signal_events_empty_text(self) -> None:
        """Return empty tuple for empty text."""
        cleaned, events = extract_signal_events("")
        self.assertEqual(cleaned, "")
        self.assertEqual(events, ())

    def test_extract_signal_events_no_signals(self) -> None:
        """Return original text when no signals present."""
        text = "Regular output without signals"
        cleaned, events = extract_signal_events(text)
        self.assertEqual(cleaned, text)
        self.assertEqual(events, ())

    def test_extract_signal_events_single_signal(self) -> None:
        """Extract a single FOREMAN_SIGNAL from text."""
        text = 'Some output\nFOREMAN_SIGNAL: {"type": "progress", "message": "Half done", "percent": 50}'
        cleaned, events = extract_signal_events(text)
        self.assertIn("Some output", cleaned)
        self.assertNotIn("FOREMAN_SIGNAL", cleaned)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "signal.progress")
        # A field no signal declares is not stored (FOR-143, rule 2).
        self.assertEqual(events[0].payload, {"message": "Half done"})

    def test_extract_signal_events_multiple_signals(self) -> None:
        """Extract multiple signals from text."""
        text = """
FOREMAN_SIGNAL: {"type": "progress", "message": "Half done", "percent": 50}
Some other output
FOREMAN_SIGNAL: {"type": "progress", "message": "Done", "percent": 100}
"""
        cleaned, events = extract_signal_events(text)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].payload["message"], "Half done")
        self.assertEqual(events[1].payload["message"], "Done")
        self.assertNotIn("percent", events[1].payload)

    def test_extract_signal_events_invalid_json(self) -> None:
        """Invalid signal JSON is surfaced as a diagnostic event."""
        text = "FOREMAN_SIGNAL: {not valid json}"
        cleaned, events = extract_signal_events(text)
        self.assertNotIn("FOREMAN_SIGNAL", cleaned)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "signal.invalid")
        self.assertEqual(events[0].payload["reason"], "invalid JSON")
        self.assertEqual(events[0].payload["raw"], "{not valid json}")

    def test_extract_signal_events_unknown_type(self) -> None:
        """Unknown signal types are surfaced as diagnostic events."""
        text = 'FOREMAN_SIGNAL: {"type": "unknown_type", "value": 1}'
        cleaned, events = extract_signal_events(text)
        self.assertNotIn("FOREMAN_SIGNAL", cleaned)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "signal.unknown")
        self.assertEqual(events[0].payload["type"], "unknown_type")
        self.assertEqual(events[0].payload["reason"], "unknown signal type")
        # What an unknown signal holds is not stored (FOR-143, rule 2).
        self.assertEqual(events[0].payload, {"type": "unknown_type", "reason": "unknown signal type"})


class AgentRunConfigTests(unittest.TestCase):
    """Tests for AgentRunConfig dataclass."""

    def test_defaults(self) -> None:
        """Default configuration values."""
        config = AgentRunConfig(
            backend="claude_code",
            model=None,
            prompt="",
            working_dir=Path("/tmp"),
            session_id=None,
            permission_mode="auto",
        )
        self.assertEqual(config.backend, "claude_code")
        self.assertIsNone(config.model)
        self.assertEqual(config.prompt, "")
        self.assertEqual(config.permission_mode, "auto")
        self.assertEqual(config.env, {})
        self.assertEqual(config.timeout_seconds, 0)
        self.assertEqual(config.max_cost_usd, 0.0)

    def test_full_config(self) -> None:
        """Full configuration with all fields."""
        config = AgentRunConfig(
            backend="claude_code",
            model="claude-sonnet-4-6",
            prompt="Write a function",
            working_dir=Path("/tmp/test"),
            session_id="sess-123",
            permission_mode="ask",
            disallowed_tools=("Bash",),
            extra_flags={"verbose": True},
            env={"ANTHROPIC_BASE_URL": "https://api.minimax.io/anthropic"},
            timeout_seconds=600,
            max_cost_usd=5.0,
        )
        self.assertEqual(config.model, "claude-sonnet-4-6")
        self.assertEqual(config.session_id, "sess-123")
        self.assertEqual(config.disallowed_tools, ("Bash",))
        self.assertEqual(config.env["ANTHROPIC_BASE_URL"], "https://api.minimax.io/anthropic")


class AgentEventTests(unittest.TestCase):
    """Tests for AgentEvent dataclass."""

    def test_event_defaults(self) -> None:
        """Event has auto-generated timestamp."""
        event = AgentEvent(event_type="agent.message")
        self.assertEqual(event.event_type, "agent.message")
        self.assertIsNotNone(event.timestamp)
        self.assertEqual(event.payload, {})

    def test_event_with_payload(self) -> None:
        """Event with custom payload."""
        event = AgentEvent(
            event_type="agent.completed",
            payload={"cost_usd": 0.05, "tokens": 100},
        )
        self.assertEqual(event.payload["cost_usd"], 0.05)


class RunWithRetryTests(unittest.TestCase):
    """Tests for run_with_retry helper."""

    def test_success_on_first_try(self) -> None:
        """Return events immediately on success."""
        runner = MagicMock()
        runner.run.return_value = iter([
            AgentEvent("agent.completed", payload={"cost_usd": 0.01}),
        ])
        config = AgentRunConfig(
            backend="claude_code",
            prompt="test",
            working_dir=Path("/tmp"),
            session_id=None,
            permission_mode="auto",
            model=None,
        )

        events = list(run_with_retry(runner, config, max_retries=0))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "agent.completed")

    def test_retries_on_infrastructure_error(self) -> None:
        """Retry on infrastructure errors."""
        runner = MagicMock()
        call_count = [0]

        def mock_run(config):
            call_count[0] += 1
            if call_count[0] < 3:
                raise InfrastructureError("Transient error")
            yield AgentEvent("agent.completed", payload={})

        runner.run = mock_run
        config = AgentRunConfig(
            backend="claude_code",
            prompt="test",
            working_dir=Path("/tmp"),
            session_id=None,
            permission_mode="auto",
            model=None,
        )

        sleep_calls = []
        events = list(run_with_retry(
            runner,
            config,
            max_retries=3,
            sleep=lambda s: sleep_calls.append(s),
        ))

        self.assertEqual(len(events), 3)  # 2 infra_error + 1 completed
        self.assertEqual(events[-1].event_type, "agent.completed")
        self.assertEqual(len(sleep_calls), 2)  # 2 retries

    def test_does_not_retry_quota_exhaustion_and_carries_the_reset(self) -> None:
        from foreman.runner import QuotaExhaustedError

        class _QuotaRunner:
            def __init__(self) -> None:
                self.calls = 0

            def run(self, config):
                self.calls += 1
                yield AgentEvent("agent.started", payload={})
                raise QuotaExhaustedError(
                    "You've hit your session limit",
                    retry_after="2026-09-04T13:20:00Z",
                    payload={"session_id": "s-q", "cost_usd": 1.5},
                )

        runner = _QuotaRunner()
        sleeps: list[float] = []
        events = list(
            run_with_retry(
                runner,
                AgentRunConfig(
                    backend="claude_code",
                    model=None,
                    prompt="Implement.",
                    working_dir=Path("."),
                    session_id=None,
                    permission_mode="default",
                ),
                max_retries=3,
                sleep=sleeps.append,
            )
        )

        self.assertEqual(runner.calls, 1)
        self.assertEqual(sleeps, [])
        self.assertEqual([event.event_type for event in events], ["agent.started", "agent.error"])
        self.assertEqual(
            events[1].payload,
            {
                "session_id": "s-q",
                "cost_usd": 1.5,
                "error": "You've hit your session limit",
                "quota_exhausted": True,
                "retry_after": "2026-09-04T13:20:00Z",
            },
        )

    def _config(self, session_id: str | None = None) -> AgentRunConfig:
        return AgentRunConfig(
            backend="claude_code",
            model=None,
            prompt="Implement the whole task.",
            working_dir=Path("."),
            session_id=session_id,
            permission_mode="default",
        )

    def test_a_retry_continues_the_session_the_failed_attempt_opened(self) -> None:
        from foreman.runner.base import RESUME_AFTER_INFRA_ERROR_PROMPT

        seen: list[AgentRunConfig] = []

        class _Runner:
            def run(self, config):
                seen.append(config)
                if len(seen) == 1:
                    yield AgentEvent("agent.session", payload={"session_id": "sess-new"})
                    yield AgentEvent("agent.cost_update", payload={"cumulative_usd": 0.4})
                    raise InfrastructureError("stream ended without a result")
                yield AgentEvent("agent.completed", payload={"cost_usd": 0.1})

        events = list(run_with_retry(_Runner(), self._config(), sleep=lambda _: None))

        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1].session_id, "sess-new")
        self.assertEqual(seen[1].prompt, RESUME_AFTER_INFRA_ERROR_PROMPT)
        infra = [event for event in events if event.event_type == "agent.infra_error"]
        self.assertEqual(len(infra), 1)
        self.assertEqual(infra[0].payload["next_attempt"], "resume")
        # What the failed attempt had already cost is reported, not lost.
        self.assertEqual(infra[0].payload["cost_usd"], 0.4)
        self.assertEqual(infra[0].payload["session_id"], "sess-new")

    def test_a_session_id_the_backend_does_not_know_is_dropped_not_retried(self) -> None:
        seen: list[AgentRunConfig] = []

        class _Runner:
            def run(self, config):
                seen.append(config)
                if config.session_id == "stale":
                    raise InfrastructureError("No conversation found with session ID: stale")
                yield AgentEvent("agent.session", payload={"session_id": "fresh"})
                yield AgentEvent("agent.completed", payload={})

        events = list(run_with_retry(_Runner(), self._config("stale"), sleep=lambda _: None))

        self.assertEqual([config.session_id for config in seen], ["stale", None])
        self.assertEqual(seen[1].prompt, "Implement the whole task.")
        infra = [event for event in events if event.event_type == "agent.infra_error"]
        self.assertEqual(infra[0].payload["next_attempt"], "session_dropped")
        self.assertEqual(infra[0].payload["dropped_session_id"], "stale")
        self.assertEqual(events[-1].event_type, "agent.completed")

    def test_a_resumed_session_the_backend_refuses_starts_fresh_with_the_whole_prompt(self) -> None:
        seen: list[AgentRunConfig] = []

        class _Runner:
            def run(self, config):
                seen.append(config)
                if config.session_id == "stale":
                    raise InfrastructureError("No conversation found with session ID: stale")
                yield AgentEvent("agent.completed", payload={})

        # Resumed with only the answer as its message; the whole prompt rides along.
        config = replace(
            self._config("stale"),
            prompt="You asked: Q?\nA person answered: yes",
            fallback_prompt="Implement the whole task.\n\nYou asked: Q?\nA person answered: yes",
        )
        list(run_with_retry(_Runner(), config, sleep=lambda _: None))

        self.assertEqual(seen[0].prompt, "You asked: Q?\nA person answered: yes")
        self.assertIsNone(seen[1].session_id)
        self.assertEqual(
            seen[1].prompt, "Implement the whole task.\n\nYou asked: Q?\nA person answered: yes"
        )

    def test_a_session_that_fails_twice_before_starting_is_dropped(self) -> None:
        seen: list[AgentRunConfig] = []

        class _Runner:
            def run(self, config):
                seen.append(config)
                if config.session_id:
                    raise InfrastructureError("exited with code 1")
                yield AgentEvent("agent.completed", payload={})

        list(run_with_retry(_Runner(), self._config("old"), sleep=lambda _: None))

        # One plain replay in case the failure was transient, then a fresh session.
        self.assertEqual([config.session_id for config in seen], ["old", "old", None])

    def test_a_failure_without_any_session_replays_the_prompt(self) -> None:
        seen: list[AgentRunConfig] = []

        class _Runner:
            def run(self, config):
                seen.append(config)
                if len(seen) == 1:
                    raise InfrastructureError("could not start")
                yield AgentEvent("agent.completed", payload={})

        events = list(run_with_retry(_Runner(), self._config(), sleep=lambda _: None))

        self.assertEqual(seen[1].prompt, "Implement the whole task.")
        self.assertIsNone(seen[1].session_id)
        self.assertEqual(events[0].payload["next_attempt"], "replay")
        self.assertNotIn("cost_usd", events[0].payload)

    def test_does_not_retry_preflight_error(self) -> None:
        """Preflight failures should fail fast without infrastructure retries."""
        runner = MagicMock()
        runner.run.side_effect = PreflightError("Claude Code preflight failed")
        config = AgentRunConfig(
            backend="claude_code",
            prompt="test",
            working_dir=Path("/tmp"),
            session_id=None,
            permission_mode="auto",
            model=None,
        )

        sleep_calls = []
        events = list(
            run_with_retry(
                runner,
                config,
                max_retries=3,
                sleep=lambda seconds: sleep_calls.append(seconds),
            )
        )

        self.assertEqual([event.event_type for event in events], ["agent.error"])
        self.assertTrue(events[0].payload["preflight_failed"])
        self.assertEqual(sleep_calls, [])


class ClaudeCodeRunnerTests(unittest.TestCase):
    """Tests for ClaudeCodeRunner."""

    def setUp(self) -> None:
        self.runner = ClaudeCodeRunner()
        self.config = AgentRunConfig(
            backend="claude_code",
            prompt="Test prompt",
            working_dir=Path("/tmp"),
            session_id=None,
            permission_mode="auto",
            model=None,
        )

    def test_build_command_basic(self) -> None:
        """Build basic command without extras."""
        cmd = self.runner.build_command(self.config)
        self.assertEqual(cmd[0], "claude")
        self.assertIn("--print", cmd)
        self.assertIn("--output-format", cmd)
        self.assertIn("stream-json", cmd)

    def test_build_command_with_model(self) -> None:
        """Build command with model selection."""
        config = AgentRunConfig(
            backend="claude_code",
            model="claude-opus-4-6",
            prompt="test",
            working_dir=Path("/tmp"),
            session_id=None,
            permission_mode="auto",
        )
        cmd = self.runner.build_command(config)
        self.assertIn("--model", cmd)
        self.assertIn("claude-opus-4-6", cmd)

    def test_build_command_with_session(self) -> None:
        """Build command with session resume."""
        config = AgentRunConfig(
            backend="claude_code",
            prompt="test",
            working_dir=Path("/tmp"),
            session_id="sess-abc123",
            permission_mode="auto",
            model=None,
        )
        cmd = self.runner.build_command(config)
        self.assertIn("--resume", cmd)
        self.assertIn("sess-abc123", cmd)

    def test_build_command_with_disallowed_tools(self) -> None:
        """Build command with disallowed tools."""
        config = AgentRunConfig(
            backend="claude_code",
            prompt="test",
            working_dir=Path("/tmp"),
            session_id=None,
            permission_mode="auto",
            model=None,
            disallowed_tools=("Bash", "Write"),
        )
        cmd = self.runner.build_command(config)
        self.assertIn("--disallowed-tools", cmd)
        self.assertIn("Bash,Write", cmd)


if __name__ == "__main__":
    unittest.main()
