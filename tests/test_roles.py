"""Tests for declarative role loading and prompt rendering."""

from __future__ import annotations

from pathlib import Path
import tempfile
import textwrap
import unittest

from foreman.definitions.roles import (
    RoleLoadError,
    default_roles_dir,
    load_roles,
)


class RoleLoaderTests(unittest.TestCase):
    """Verify Foreman's role loader behavior."""

    def create_directory(self) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        return Path(temp_dir.name)

    def test_loads_shipped_roles(self) -> None:
        roles = load_roles(default_roles_dir())

        self.assertEqual(
            set(roles),
            {
                "code_reviewer",
                "planner",
                "developer",
                "frontier_reviewer",
                "security_reviewer",
                "triage_reviewer",
            },
        )
        self.assertTrue(roles["developer"].agent.session_persistence)
        # Time and spend to build the change and run its tests (FOR-221).
        self.assertEqual(roles["code_reviewer"].completion.max_cost_usd, 15.0)
        self.assertEqual(roles["code_reviewer"].completion.timeout_minutes, 30)
        self.assertEqual(roles["code_reviewer"].agent.model, "")
        self.assertTrue(roles["code_reviewer"].completion.output.approve_needs_tests)

    def test_loads_agent_env_table(self) -> None:
        roles_dir = self.create_directory()
        role_text = textwrap.dedent(
            """
            [role]
            id = "worker"
            name = "Worker"
            description = "Used for env validation"

            [agent]
            backend = "claude_code"
            model = "minimax-m3"
            session_persistence = true
            permission_mode = "bypassPermissions"

            [agent.env]
            ANTHROPIC_BASE_URL = "https://api.minimax.io/anthropic"
            ANTHROPIC_AUTH_TOKEN = "env:MINIMAX_API_KEY"

            [agent.tools]
            allowed = []
            disallowed = []

            [prompt]
            template = "Hello {task_title}"

            [completion]
            marker = "TASK_COMPLETE"
            timeout_minutes = 5
            max_cost_usd = 1.0
            """
        ).strip()
        (roles_dir / "worker.toml").write_text(role_text, encoding="utf-8")

        role = load_roles(roles_dir)["worker"]

        self.assertEqual(
            role.agent.env,
            {
                "ANTHROPIC_BASE_URL": "https://api.minimax.io/anthropic",
                "ANTHROPIC_AUTH_TOKEN": "env:MINIMAX_API_KEY",
            },
        )

    def test_rejects_non_string_agent_env_values(self) -> None:
        roles_dir = self.create_directory()
        role_text = textwrap.dedent(
            """
            [role]
            id = "worker"
            name = "Worker"
            description = "Used for env validation"

            [agent]
            backend = "claude_code"
            model = "minimax-m3"
            session_persistence = true
            permission_mode = "bypassPermissions"

            [agent.env]
            ANTHROPIC_AUTH_TOKEN = 123

            [agent.tools]
            allowed = []
            disallowed = []

            [prompt]
            template = "Hello {task_title}"

            [completion]
            marker = "TASK_COMPLETE"
            timeout_minutes = 5
            max_cost_usd = 1.0
            """
        ).strip()
        (roles_dir / "worker.toml").write_text(role_text, encoding="utf-8")

        with self.assertRaises(RoleLoadError):
            load_roles(roles_dir)

    def test_render_prompt_injects_completion_marker_and_signal_docs(self) -> None:
        developer = load_roles(default_roles_dir())["developer"]

        prompt = developer.render_prompt(
            {
                "task_title": "Add store loader",
                "task_type": "feature",
                "branch_name": "feat/example",
                "task_description": "Read config from disk.",
                "acceptance_criteria": "Loader reads TOML and tests pass.",
                "sprint_context": "Sprint 1",
                "project_status": "On track",
                "repo_instructions": "Follow AGENTS.md",
                "spec_path": "docs/specs/engine-design-v3.md",
                "previous_feedback": "Address the reviewer note.",
            }
        )

        self.assertIn("## Task: Add store loader", prompt)
        self.assertIn("Branch: feat/example", prompt)
        self.assertIn("`TASK_COMPLETE`", prompt)
        self.assertIn("FOREMAN_SIGNAL:", prompt)
        self.assertIn("Address the reviewer note.", prompt)

    def test_the_shipped_developer_runs_the_tests_of_its_change_not_the_whole_command(self) -> None:
        # The engine's test step establishes the whole command's result once
        # on the commit; the developer is not asked to produce it too.
        developer = load_roles(default_roles_dir())["developer"]
        prompt = developer.render_prompt({"branch_name": "b"})
        self.assertIn("run the tests your change touches", prompt)
        self.assertIn("Do not run the\n  project's whole test command to prove the task", prompt)
        self.assertIn("the engine\n  runs it once on your commit and records the result", prompt)
        self.assertNotIn("run the test suite yourself", prompt)
        self.assertNotIn("independently after review", prompt)

    def test_shipped_developers_carry_the_environment_placeholder(self) -> None:
        for role_id in ("developer",):
            role = load_roles(default_roles_dir())[role_id]
            self.assertIn("{environment_rules}", role.prompt_template)
            self.assertNotIn("./venv/bin/python", role.prompt_template)

    def test_environment_rules_line_vanishes_when_empty(self) -> None:
        developer = load_roles(default_roles_dir())["developer"]
        empty = developer.render_prompt({"branch_name": "b"})
        self.assertNotIn("\n- \n", empty)
        self.assertNotIn("\n\n- Commit small", empty)
        filled = developer.render_prompt({"environment_rules": "- Use X."})
        self.assertIn("- Use X.\n- Commit small", filled)

    def test_role_text_without_the_placeholder_renders(self) -> None:
        developer = load_roles(default_roles_dir())["developer"]
        old = developer.prompt_template.replace("{environment_rules}\n", "")
        from dataclasses import replace

        prompt = replace(developer, prompt_template=old).render_prompt(
            {"environment_rules": "- Use X."}
        )
        self.assertNotIn("Use X.", prompt)

    def test_duplicate_role_ids_are_rejected(self) -> None:
        roles_dir = self.create_directory()
        role_template = textwrap.dedent(
            """
            [role]
            id = "duplicate"
            name = "Duplicate"
            description = "Used for duplicate-id validation"

            [agent]
            backend = "claude_code"
            model = ""
            session_persistence = false
            permission_mode = "bypassPermissions"

            [agent.tools]
            allowed = []
            disallowed = []

            [prompt]
            template = "Hello {task_title}"

            [completion]
            marker = "TASK_COMPLETE"
            timeout_minutes = 5
            max_cost_usd = 1.0
            """
        ).strip()
        (roles_dir / "one.toml").write_text(role_template, encoding="utf-8")
        (roles_dir / "two.toml").write_text(role_template, encoding="utf-8")

        with self.assertRaises(RoleLoadError):
            load_roles(roles_dir)

    def test_a_template_with_a_placeholder_the_composer_cannot_fill_is_refused_when_loaded(self) -> None:
        roles_dir = self.create_directory()
        invalid_role = textwrap.dedent(
            """
            [role]
            id = "invalid_template"
            name = "Invalid Template"
            description = "Used for render failure validation"

            [agent]
            backend = "claude_code"
            model = ""
            session_persistence = false
            permission_mode = "bypassPermissions"

            [agent.tools]
            allowed = []
            disallowed = []

            [prompt]
            template = "Hello {task_title!z}"

            [completion]
            marker = "TASK_COMPLETE"
            timeout_minutes = 5
            max_cost_usd = 1.0
            """
        ).strip()
        role_path = roles_dir / "invalid.toml"
        role_path.write_text(invalid_role, encoding="utf-8")
        # Refused where it enters, naming the placeholder (FOR-298), not when a step renders it.
        with self.assertRaisesRegex(RoleLoadError, r"\{task_title!z\}"):
            load_roles(roles_dir)


if __name__ == "__main__":
    unittest.main()
