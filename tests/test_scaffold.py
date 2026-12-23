"""Tests for repo scaffold generation helpers."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from foreman.repo.adrs import MARKER as ADR_INDEX_MARKER
from foreman.repo.scaffold import (
    LAYOUT_END,
    LAYOUT_START,
    default_project_settings,
    default_test_command,
    detect_repo_layouts,
    scaffold_repository,
)


class ScaffoldGenerationTests(unittest.TestCase):
    """Verify the generated repo scaffold matches the current spec slice."""

    def create_repo_path(self) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        return Path(temp_dir.name) / "repo"

    def test_scaffold_repository_creates_minimal_files_and_renders_agents(self) -> None:
        repo_path = self.create_repo_path()
        result = scaffold_repository(
            repo_path,
            project_name="Sample Project",
            spec_path="docs/spec.md",
            default_branch="main",
            test_command="./venv/bin/python -m unittest discover -s tests",
        )

        self.assertEqual(
            [(artifact.path, artifact.action) for artifact in result.artifacts],
            [
                ("docs/adr/", "created"),
                ("docs/adr/README.md", "created"),
                ("changes/README.md", "created"),
                ("docs/ARCHITECTURE.md", "created"),
                (".foreman/", "created"),
                (".gitignore", "created"),
                ("AGENTS.md", "created"),
            ],
        )
        self.assertTrue((repo_path / "docs" / "adr").is_dir())
        self.assertTrue((repo_path / ".foreman").is_dir())
        self.assertEqual(
            (repo_path / ".gitignore").read_text(encoding="utf-8"),
            ".foreman/\n",
        )

        agents_text = (repo_path / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Project: Sample Project", agents_text)
        self.assertIn("Spec: docs/spec.md", agents_text)
        self.assertIn("Never work directly on `main`", agents_text)
        self.assertIn("- Run `./venv/bin/python -m unittest discover -s tests` before", agents_text)
        self.assertIn(LAYOUT_START, agents_text)
        self.assertIn(LAYOUT_END, agents_text)
        self.assertIn("FOREMAN_SIGNAL", agents_text)
        self.assertIn("TASK_COMPLETE", agents_text)
        self.assertIn("Never edit files under `.foreman/`", agents_text)
        self.assertIn(ADR_INDEX_MARKER, (repo_path / "docs/adr/README.md").read_text(encoding="utf-8"))
        self.assertIn("# Change files", (repo_path / "changes/README.md").read_text(encoding="utf-8"))
        self.assertIn("Sample Project", (repo_path / "docs/ARCHITECTURE.md").read_text(encoding="utf-8"))

    def test_scaffold_repository_is_idempotent_and_preserves_existing_files(self) -> None:
        repo_path = self.create_repo_path()
        (repo_path / "docs" / "adr").mkdir(parents=True)
        (repo_path / "changes").mkdir(parents=True)
        (repo_path / "AGENTS.md").write_text("# Custom Instructions\n", encoding="utf-8")
        (repo_path / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        (repo_path / "docs" / "ARCHITECTURE.md").write_text("# My Architecture\n", encoding="utf-8")
        (repo_path / "changes" / "README.md").write_text("# My Changes\n", encoding="utf-8")
        (repo_path / "docs" / "adr" / "README.md").write_text("# My ADRs\n", encoding="utf-8")

        first = scaffold_repository(
            repo_path,
            project_name="Sample Project",
            spec_path="docs/spec.md",
            default_branch="main",
            test_command="./venv/bin/python -m unittest discover -s tests",
        )
        second = scaffold_repository(
            repo_path,
            project_name="Sample Project",
            spec_path="docs/spec.md",
            default_branch="main",
            test_command="./venv/bin/python -m unittest discover -s tests",
        )

        self.assertEqual((repo_path / "AGENTS.md").read_text(encoding="utf-8"), "# Custom Instructions\n")
        self.assertEqual((repo_path / "docs/ARCHITECTURE.md").read_text(encoding="utf-8"), "# My Architecture\n")
        self.assertEqual((repo_path / "changes/README.md").read_text(encoding="utf-8"), "# My Changes\n")
        self.assertEqual((repo_path / "docs/adr/README.md").read_text(encoding="utf-8"), "# My ADRs\n")
        self.assertEqual(
            (repo_path / ".gitignore").read_text(encoding="utf-8"),
            "node_modules/\n.foreman/\n",
        )
        self.assertEqual(
            [(artifact.path, artifact.action) for artifact in first.artifacts],
            [
                ("docs/adr/", "unchanged"),
                ("docs/adr/README.md", "unchanged"),
                ("changes/README.md", "unchanged"),
                ("docs/ARCHITECTURE.md", "unchanged"),
                (".foreman/", "created"),
                (".gitignore", "updated"),
                ("AGENTS.md", "unchanged"),
            ],
        )
        self.assertEqual(
            [(artifact.path, artifact.action) for artifact in second.artifacts],
            [
                ("docs/adr/", "unchanged"),
                ("docs/adr/README.md", "unchanged"),
                ("changes/README.md", "unchanged"),
                ("docs/ARCHITECTURE.md", "unchanged"),
                (".foreman/", "unchanged"),
                (".gitignore", "unchanged"),
                ("AGENTS.md", "unchanged"),
            ],
        )

    def test_detect_repo_layouts_covers_each_stack_and_mixed_stacks(self) -> None:
        cases = [
            ("empty", [], []),
            ("python", ["pyproject.toml"], ["Python"]),
            ("js_root", ["package.json"], ["JavaScript / TypeScript"]),
            ("js_frontend", ["frontend/package.json"], ["JavaScript / TypeScript"]),
            ("go", ["go.mod"], ["Go"]),
            ("rust", ["Cargo.toml"], ["Rust"]),
            ("dotnet_root", ["App.sln"], ["C# / .NET"]),
            ("dotnet_nested", ["Plugin/Plugin.csproj"], ["C# / .NET"]),
            (
                "mixed_python_js_dotnet",
                ["pyproject.toml", "frontend/package.json", "DesktopAppPlugin/Plugin.sln"],
                ["Python", "JavaScript / TypeScript", "C# / .NET"],
            ),
        ]
        for label, markers, expected_names in cases:
            with self.subTest(label=label):
                repo_path = self.create_repo_path()
                repo_path.mkdir(parents=True)
                for marker in markers:
                    target = repo_path / marker
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("", encoding="utf-8")

                stacks = detect_repo_layouts(repo_path)
                self.assertEqual([stack.name for stack in stacks], expected_names)

                scaffold_repository(
                    repo_path,
                    project_name="Multi",
                    spec_path="docs/spec.md",
                    default_branch="main",
                    test_command="pytest -q",
                )
                agents = (repo_path / "AGENTS.md").read_text(encoding="utf-8")
                arch = (repo_path / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
                for stack in stacks:
                    self.assertIn(stack.name, agents)
                    self.assertIn(stack.test_command, agents)
                    self.assertIn(stack.name, arch)


class NewProjectDefaultsTests(unittest.TestCase):
    def test_the_default_worker_model_is_one_the_dashboard_offers(self) -> None:
        from foreman.services.definition_forms import _KNOWN_MODELS
        from foreman.repo.scaffold import DEFAULT_DEFAULT_MODEL

        self.assertIn(DEFAULT_DEFAULT_MODEL, _KNOWN_MODELS)

    def test_a_new_project_waits_for_a_person_at_the_merge(self) -> None:
        from foreman.repo.scaffold import default_project_settings, new_project_settings

        self.assertEqual(new_project_settings()["merge_approval"], "human")
        # Re-running `foreman init` on a project fills in only these, which set no policy.
        self.assertNotIn("merge_approval", default_project_settings())

    def test_a_new_project_names_the_label_the_task_choice_reads(self) -> None:
        from foreman.domain.settings import ProjectSettings
        from foreman.engine.selection import ALONE_LABEL
        from foreman.repo.scaffold import default_project_settings, new_project_settings

        first = new_project_settings()
        self.assertEqual(list(ProjectSettings.from_raw(first).labels), [ALONE_LABEL])
        # Each project has labels of its own to change.
        first["labels"]["ui"] = "changes what a person sees"
        self.assertEqual(list(new_project_settings()["labels"]), [ALONE_LABEL])
        # Re-running `foreman init` changes no project's labels.
        self.assertNotIn("labels", default_project_settings())


class InitFitsTheRepositoryStackTests(unittest.TestCase):
    """What `foreman init` writes follows the stacks the repository shows (FOR-F1)."""

    def create_repo_path(self) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        return Path(temp_dir.name) / "repo"

    def _init_agents(self, repo_path: Path) -> str:
        scaffold_repository(
            repo_path,
            project_name="Sample Project",
            spec_path="docs/spec.md",
            default_branch="main",
            test_command=default_test_command(repo_path),
        )
        return (repo_path / "AGENTS.md").read_text(encoding="utf-8")

    def test_a_repository_with_no_python_gets_no_python_rules_or_command(self) -> None:
        # FOR-F1: an empty repository and a .NET one were given ./venv rules
        # and `./venv/bin/python -m unittest` as their test command.
        empty = self.create_repo_path()
        empty.mkdir(parents=True)
        self.assertEqual(default_test_command(empty), "")
        self.assertEqual(default_project_settings()["test_command"], "")
        agents = self._init_agents(empty)
        self.assertNotIn("venv", agents)
        self.assertNotIn("python", agents.lower())
        self.assertIn("No test command is set yet", agents)

        dotnet = self.create_repo_path()
        dotnet.mkdir(parents=True)
        (dotnet / "Design.sln").write_text("", encoding="utf-8")
        self.assertEqual(default_test_command(dotnet), "dotnet test")
        agents = self._init_agents(dotnet)
        self.assertNotIn("venv", agents)
        self.assertNotIn("python", agents.lower())
        self.assertIn("- Run `dotnet test` before marking work complete", agents)

    def test_a_python_repository_keeps_its_virtualenv_rules(self) -> None:
        with_venv = self.create_repo_path()
        (with_venv / "venv").mkdir(parents=True)
        (with_venv / "pyproject.toml").write_text("", encoding="utf-8")
        self.assertEqual(default_test_command(with_venv), "./venv/bin/python -m pytest tests -q")
        agents = self._init_agents(with_venv)
        self.assertIn("## Environment", agents)
        self.assertIn("- Use `./venv/bin/python` and `./venv/bin/pip`", agents)
        self.assertIn("- Run `./venv/bin/python -m pytest tests -q` before", agents)

        without_venv = self.create_repo_path()
        without_venv.mkdir(parents=True)
        (without_venv / "pyproject.toml").write_text("", encoding="utf-8")
        agents = self._init_agents(without_venv)
        self.assertIn("virtual environment; never use system Python", agents)
        self.assertNotIn("./venv/bin/python", agents)

    def test_a_repository_with_two_stacks_runs_both_test_commands(self) -> None:
        repo = self.create_repo_path()
        repo.mkdir(parents=True)
        (repo / "go.mod").write_text("", encoding="utf-8")
        (repo / "Cargo.toml").write_text("", encoding="utf-8")
        self.assertEqual(default_test_command(repo), "go test ./... && cargo test")


class InitWritesOnlyACommandItCanStandBehindTests(unittest.TestCase):
    """A marker file alone does not make the project's enforced test command (FOR-236)."""

    STUB = '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}'

    def repo(self, files: dict[str, str]) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "repo"
        root.mkdir(parents=True)
        for name, content in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return root

    def agents(self, root: Path) -> str:
        scaffold_repository(
            root,
            project_name="Sample",
            spec_path="docs/spec.md",
            default_branch="main",
            test_command=default_test_command(root),
        )
        return (root / "AGENTS.md").read_text(encoding="utf-8")

    def test_a_python_repository_with_a_tooling_only_package_json_runs_pytest_alone(self) -> None:
        for label, package in [
            ("no scripts", '{"devDependencies": {"prettier": "3"}}'),
            ("npm's placeholder", self.STUB),
            ("not json", ""),
        ]:
            with self.subTest(label):
                root = self.repo({"pyproject.toml": "", "package.json": package})
                self.assertEqual(default_test_command(root), "pytest tests -q")
                agents = self.agents(root)
                self.assertIn("- Run `pytest tests -q` before marking work complete", agents)
                self.assertIn("suggested test command `npm test`, not checked", agents)

    def test_npm_test_is_written_for_a_real_test_script_and_run_is_passed_to_vitest_only(self) -> None:
        cases = [
            ('{"scripts": {"test": "jest"}}', "npm test"),
            ('{"scripts": {"test": "node --test"}}', "npm test"),
            ('{"scripts": {"test": "vitest"}}', "npm test -- --run"),
            ('{"scripts": {"test": "NODE_ENV=test ./node_modules/.bin/vitest --coverage"}}', "npm test -- --run"),
            ('{"scripts": {"test": "vitest run"}}', "npm test"),
        ]
        for package, expected in cases:
            with self.subTest(package):
                self.assertEqual(default_test_command(self.repo({"package.json": package})), expected)

    def test_of_two_package_json_files_the_one_with_tests_is_run(self) -> None:
        root = self.repo(
            {"package.json": self.STUB, "frontend/package.json": '{"scripts": {"test": "vitest"}}'}
        )
        self.assertEqual(default_test_command(root), "npm --prefix frontend test -- --run")
        both = self.repo(
            {
                "package.json": '{"scripts": {"test": "jest"}}',
                "frontend/package.json": '{"scripts": {"test": "vitest"}}',
            }
        )
        self.assertEqual(
            default_test_command(both), "npm test && npm --prefix frontend test -- --run"
        )

    def test_dotnet_test_is_written_only_where_it_has_something_to_run(self) -> None:
        cases = [
            ({"App.sln": ""}, "dotnet test"),
            ({"App.slnx": ""}, "dotnet test"),
            ({"App.csproj": ""}, "dotnet test"),
            ({"App.sln": "", "App.csproj": ""}, "dotnet test"),
            ({"src/App.sln": ""}, "dotnet test src/App.sln"),
            ({"my app/App.sln": ""}, "dotnet test 'my app/App.sln'"),
            # No solution or project file at the root, and nothing that says
            # which project below it holds the tests.
            ({"Plugin/Plugin.csproj": ""}, ""),
            ({"a/A.sln": "", "b/B.sln": ""}, ""),
            ({"A.sln": "", "B.sln": ""}, ""),
            ({"A.csproj": "", "B.csproj": ""}, ""),
        ]
        for files, expected in cases:
            with self.subTest(sorted(files)):
                self.assertEqual(default_test_command(self.repo(files)), expected)

    def test_of_two_stacks_the_certain_one_is_written(self) -> None:
        root = self.repo({"go.mod": "", "Plugin/Plugin.csproj": ""})
        self.assertEqual(default_test_command(root), "go test ./...")
        self.assertEqual(
            [(stack.name, stack.certain) for stack in detect_repo_layouts(root)],
            [("Go", True), ("C# / .NET", False)],
        )

    def test_with_nothing_certain_agents_md_says_so_and_lists_what_was_detected(self) -> None:
        root = self.repo({"package.json": self.STUB, "Plugin/Plugin.csproj": ""})
        self.assertEqual(default_test_command(root), "")
        agents = self.agents(root)
        self.assertIn("No test command is set yet", agents)
        self.assertIn("foreman config <project> --set test_command=...", agents)
        self.assertNotIn("before marking work complete", agents)
        suggestion = next(
            line for line in agents.splitlines() if line.startswith("- Detected, as a suggestion only:")
        )
        self.assertIn(
            "`npm test` (JavaScript / TypeScript: the `test` script in `package.json` is npm's placeholder)",
            suggestion,
        )
        self.assertIn("`dotnet test <path to the solution or test project>` (C# / .NET:", suggestion)
        self.assertNotIn("--run", agents)


if __name__ == "__main__":
    unittest.main()
