"""Tests for project settings validation."""

from __future__ import annotations

import unittest

from foreman.domain.settings import (
    SettingsError,
    ProjectSettings,
    _validate_non_negative_float,
    _validate_non_negative_int,
    _validate_positive_int,
    _validate_task_selection_mode,
)


class ValidateTaskSelectionModeTests(unittest.TestCase):
    def test_defaults_to_directed(self) -> None:
        self.assertEqual(_validate_task_selection_mode(None), "directed")

    def test_accepts_directed(self) -> None:
        self.assertEqual(_validate_task_selection_mode("directed"), "directed")

    def test_accepts_autonomous(self) -> None:
        self.assertEqual(_validate_task_selection_mode("autonomous"), "autonomous")

    def test_rejects_invalid(self) -> None:
        with self.assertRaises(SettingsError):
            _validate_task_selection_mode("invalid")

    def test_rejects_non_string(self) -> None:
        with self.assertRaises(SettingsError):
            _validate_task_selection_mode(123)


class ValidatePositiveIntTests(unittest.TestCase):
    def test_defaults(self) -> None:
        self.assertEqual(_validate_positive_int(None, default=5), 5)

    def test_accepts_positive_int(self) -> None:
        self.assertEqual(_validate_positive_int(10, default=5), 10)

    def test_rejects_zero(self) -> None:
        with self.assertRaises(SettingsError):
            _validate_positive_int(0, default=5)

    def test_rejects_negative(self) -> None:
        with self.assertRaises(SettingsError):
            _validate_positive_int(-1, default=5)

    def test_rejects_float(self) -> None:
        with self.assertRaises(SettingsError):
            _validate_positive_int(3.14, default=5)


class ValidateNonNegativeIntTests(unittest.TestCase):
    def test_defaults(self) -> None:
        self.assertEqual(_validate_non_negative_int(None, default=0), 0)

    def test_accepts_zero(self) -> None:
        self.assertEqual(_validate_non_negative_int(0, default=5), 0)

    def test_accepts_positive(self) -> None:
        self.assertEqual(_validate_non_negative_int(10, default=0), 10)

    def test_rejects_negative(self) -> None:
        with self.assertRaises(SettingsError):
            _validate_non_negative_int(-1, default=0)


class ValidateNonNegativeFloatTests(unittest.TestCase):
    def test_defaults(self) -> None:
        self.assertEqual(_validate_non_negative_float(None, default=0.0), 0.0)

    def test_accepts_zero(self) -> None:
        self.assertEqual(_validate_non_negative_float(0.0, default=100.0), 0.0)

    def test_accepts_positive(self) -> None:
        self.assertEqual(_validate_non_negative_float(50.0, default=0.0), 50.0)

    def test_rejects_negative(self) -> None:
        with self.assertRaises(SettingsError):
            _validate_non_negative_float(-0.01, default=0.0)


class ProjectSettingsFromRawTests(unittest.TestCase):
    def test_empty_raw(self) -> None:
        settings = ProjectSettings.from_raw({})
        self.assertEqual(settings.task_selection_mode, "directed")
        self.assertEqual(settings.max_autonomous_tasks, 5)
        self.assertEqual(settings.max_step_visits, 5)
        self.assertEqual(settings.test_command, "")
        self.assertEqual(settings.time_limit_per_run_minutes, 0)
        self.assertEqual(settings.cost_limit_per_task_usd, 0.0)
        self.assertEqual(settings.cost_limit_per_sprint_usd, 0.0)

    def test_full_valid_raw(self) -> None:
        raw = {
            "task_selection_mode": "autonomous",
            "max_autonomous_tasks": 3,
            "max_step_visits": 10,
            "test_command": "pytest",
            "time_limit_per_run_minutes": 60,
            "cost_limit_per_task_usd": 50.0,
            "cost_limit_per_sprint_usd": 500.0,
            "time_limit_per_task_ms": 3600000,
            "completion_guard_enabled": False,
        }
        settings = ProjectSettings.from_raw(raw)
        self.assertEqual(settings.task_selection_mode, "autonomous")
        self.assertEqual(settings.max_autonomous_tasks, 3)
        self.assertEqual(settings.max_step_visits, 10)
        self.assertEqual(settings.test_command, "pytest")
        self.assertEqual(settings.time_limit_per_run_minutes, 60)
        self.assertEqual(settings.cost_limit_per_task_usd, 50.0)
        self.assertEqual(settings.cost_limit_per_sprint_usd, 500.0)
        self.assertEqual(settings.time_limit_per_task_ms, 3600000)
        self.assertFalse(settings.completion_guard_enabled)

    def test_run_time_limit_takes_minutes_zero_or_off(self) -> None:
        # FOR-223: "off" is the one way to set no limit at all.
        self.assertFalse(ProjectSettings.from_raw({}).time_limit_per_run_off)
        for raw in ("off", "OFF", " off "):
            settings = ProjectSettings.from_raw({"time_limit_per_run_minutes": raw})
            self.assertTrue(settings.time_limit_per_run_off)
            self.assertEqual(settings.time_limit_per_run_minutes, 0)
        settings = ProjectSettings.from_raw({"time_limit_per_run_minutes": 90})
        self.assertEqual(settings.time_limit_per_run_minutes, 90)
        self.assertFalse(settings.time_limit_per_run_off)
        for bad in (-1, 1.5, "never", "60", True, [60]):
            with self.assertRaisesRegex(SettingsError, "time_limit_per_run_minutes"):
                ProjectSettings.from_raw({"time_limit_per_run_minutes": bad})

    def test_token_economy_setting_defaults(self) -> None:
        settings = ProjectSettings.from_raw({})
        self.assertEqual(settings.meta_agent_model, "")
        self.assertEqual(settings.review_diff_max_chars, 16000)

    def test_token_economy_settings_parse(self) -> None:
        settings = ProjectSettings.from_raw(
            {
                "meta_agent_model": "claude-opus-4-8",
                "review_diff_max_chars": 8000,
            }
        )
        self.assertEqual(settings.meta_agent_model, "claude-opus-4-8")
        self.assertEqual(settings.review_diff_max_chars, 8000)

    def test_sprint_completion_defaults_to_a_person_and_takes_auto(self) -> None:
        self.assertEqual(ProjectSettings.from_raw({}).sprint_completion, "human")
        self.assertEqual(ProjectSettings.from_raw({"sprint_completion": "auto"}).sprint_completion, "auto")
        with self.assertRaises(SettingsError):
            ProjectSettings.from_raw({"sprint_completion": "sometimes"})

    def test_review_diff_max_chars_must_be_positive(self) -> None:
        with self.assertRaises(SettingsError):
            ProjectSettings.from_raw({"review_diff_max_chars": 0})

    def test_invalid_mode(self) -> None:
        with self.assertRaises(SettingsError):
            ProjectSettings.from_raw({"task_selection_mode": "invalid"})

    def test_negative_max_visits(self) -> None:
        with self.assertRaises(SettingsError):
            ProjectSettings.from_raw({"max_step_visits": -1})


class WorktreeBudgetSettingsTests(unittest.TestCase):
    """The disk-use cap and the per-worktree environment command."""

    def test_defaults_bound_disk_use_and_leave_setup_opt_in(self) -> None:
        settings = ProjectSettings.from_raw({})

        self.assertEqual(settings.max_live_worktrees, 4)
        self.assertEqual(settings.worktree_setup_command, "")
        self.assertEqual(settings.worktree_setup_timeout_seconds, 1800)

    def test_zero_opts_out_of_the_cap(self) -> None:
        self.assertEqual(
            ProjectSettings.from_raw({"max_live_worktrees": 0}).max_live_worktrees, 0
        )

    def test_rejects_a_negative_cap(self) -> None:
        with self.assertRaises(SettingsError):
            ProjectSettings.from_raw({"max_live_worktrees": -1})

    def test_rejects_a_negative_setup_timeout(self) -> None:
        with self.assertRaises(SettingsError):
            ProjectSettings.from_raw({"worktree_setup_timeout_seconds": -5})

    def test_accepts_a_setup_command(self) -> None:
        settings = ProjectSettings.from_raw(
            {"worktree_setup_command": "python -m venv venv"}
        )

        self.assertEqual(settings.worktree_setup_command, "python -m venv venv")
