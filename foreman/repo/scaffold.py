"""Repository scaffold generation helpers for Foreman."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
import shlex
from typing import Any, Literal

from ..domain.errors import ForemanError
from ..domain.labels import ALONE_LABEL
from ..domain.on_a_copy import refuse_on_a_copy
from ..data import TEMPLATES_DIR
from .adrs import MARKER as ADR_INDEX_MARKER

_TEMPLATES_DIR = TEMPLATES_DIR
DEFAULT_CONTEXT_DIR = ".foreman"


def inside_runtime_dir(path: Path) -> bool:
    """Whether ``path`` is in Foreman's runtime directory, where worktrees and sandboxes live."""

    resolved = path.expanduser().resolve()
    return any(part.name == DEFAULT_CONTEXT_DIR for part in (resolved, *resolved.parents))


#: A project whose stack is not recognised starts with no test command: the
#: run_tests step then says it is not configured, rather than running a
#: command written for another language (FOR-F1).
DEFAULT_TEST_COMMAND = ""
DEFAULT_DEFAULT_BRANCH = "main"
DEFAULT_DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_WORKFLOW_ID = "development"
DEFAULT_TASK_SELECTION_MODE = "directed"

#: What a new project starts with where the policy matrix's built-in default
#: (ADR-0014) would let the engine act alone: a merge into the default branch
#: waits for a person until the project's settings say otherwise. Applied to
#: new projects only, so re-running `foreman init` changes no project's policy.
NEW_PROJECT_POLICY: dict[str, str] = {"merge_approval": "human"}

#: The labels a new project names (ADR-0041), so a task can carry them from the
#: start. New projects only: `foreman init` run again changes no project's labels.
NEW_PROJECT_LABELS: dict[str, str] = {
    ALONE_LABEL: (
        "nothing else runs beside it: a schema migration, a dependency upgrade, "
        "a rename across the repository"
    ),
}

ArtifactAction = Literal["created", "updated", "unchanged"]


class ScaffoldError(ForemanError):
    """Raised when Foreman cannot scaffold or initialize a target repository."""


@dataclass(slots=True)
class ScaffoldArtifact:
    """One scaffold artifact and how the current run affected it."""

    path: str
    action: ArtifactAction


@dataclass(slots=True)
class ScaffoldResult:
    """Summary of one scaffold generation run."""

    repo_path: Path
    artifacts: tuple[ScaffoldArtifact, ...]


def default_project_settings(
    *,
    test_command: str | None = None,
    default_model: str | None = None,
) -> dict[str, Any]:
    """Return the baseline project settings for a new scaffolded project."""

    return {
        "default_model": default_model or DEFAULT_DEFAULT_MODEL,
        "task_selection_mode": DEFAULT_TASK_SELECTION_MODE,
        "context_dir": DEFAULT_CONTEXT_DIR,
        "test_command": (test_command or DEFAULT_TEST_COMMAND).strip(),
        "max_step_visits": 5,
        "max_infra_retries": 3,
        "write_checkpoint_notes": False,
        "generate_changelog": False,
        "generate_copies": False,
        "adr_dir": "docs/adr",
    }


def new_project_settings(
    *,
    test_command: str | None = None,
    default_model: str | None = None,
) -> dict[str, Any]:
    """Return the settings a project starts with, from a terminal or the dashboard."""

    return {
        **default_project_settings(test_command=test_command, default_model=default_model),
        **NEW_PROJECT_POLICY,
        "labels": dict(NEW_PROJECT_LABELS),
    }


def scaffold_repository(
    repo_path: str | Path,
    *,
    project_name: str,
    spec_path: str,
    default_branch: str,
    test_command: str,
) -> ScaffoldResult:
    """Create the minimal spec-defined repository scaffold without overwriting user files."""

    refuse_on_a_copy()
    root = Path(repo_path).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    stacks = detect_repo_layouts(root)
    layout_block = render_layout_block(root, test_command=test_command, stacks=stacks)

    artifacts: list[ScaffoldArtifact] = []
    docs_dir = root / "docs"
    adr_dir = docs_dir / "adr"
    adr_readme = adr_dir / "README.md"
    changes_dir = root / "changes"
    changes_readme = changes_dir / "README.md"
    architecture_path = docs_dir / "ARCHITECTURE.md"
    context_dir = root / DEFAULT_CONTEXT_DIR
    gitignore_path = root / ".gitignore"
    agents_path = root / "AGENTS.md"

    docs_dir.mkdir(parents=True, exist_ok=True)
    artifacts.append(
        ScaffoldArtifact(path="docs/adr/", action=_ensure_directory(adr_dir))
    )
    artifacts.append(
        ScaffoldArtifact(
            path="docs/adr/README.md",
            action=_ensure_file_if_absent(adr_readme, _render_adr_readme(project_name)),
        )
    )
    changes_dir.mkdir(parents=True, exist_ok=True)
    artifacts.append(
        ScaffoldArtifact(
            path="changes/README.md",
            action=_ensure_file_if_absent(changes_readme, _render_changes_readme()),
        )
    )
    artifacts.append(
        ScaffoldArtifact(
            path="docs/ARCHITECTURE.md",
            action=_ensure_file_if_absent(
                architecture_path,
                _render_architecture_md(
                    project_name=project_name,
                    spec_path=spec_path,
                    stacks=stacks,
                ),
            ),
        )
    )
    artifacts.append(
        ScaffoldArtifact(path=f"{DEFAULT_CONTEXT_DIR}/", action=_ensure_directory(context_dir))
    )
    artifacts.append(
        ScaffoldArtifact(path=".gitignore", action=_ensure_gitignore_entry(gitignore_path))
    )
    artifacts.append(
        ScaffoldArtifact(
            path="AGENTS.md",
            action=_ensure_agents_file(
                agents_path,
                project_name=project_name,
                spec_path=spec_path,
                default_branch=default_branch,
                test_command=test_command,
                layout_block=layout_block,
                repo_path=root,
                stacks=stacks,
            ),
        )
    )
    return ScaffoldResult(repo_path=root, artifacts=tuple(artifacts))


def resolve_spec_path(repo_path: str | Path, spec_path: str | Path) -> tuple[str, Path]:
    """Resolve a spec path and return its persisted reference plus absolute path."""

    repo_root = Path(repo_path).expanduser().resolve()
    raw_path = Path(spec_path).expanduser()
    candidate_paths: list[Path] = []
    if raw_path.is_absolute():
        candidate_paths.append(raw_path.resolve())
    else:
        candidate_paths.append((repo_root / raw_path).resolve())
        candidate_paths.append((Path.cwd() / raw_path).resolve())

    for candidate in candidate_paths:
        if candidate.is_file():
            return _reference_path(repo_root, candidate), candidate
    raise ScaffoldError(f"Spec path {spec_path!r} does not exist.")


def generate_project_id(name: str, repo_path: str | Path) -> str:
    """Return a readable stable project identifier candidate."""

    slug = _slugify(name)
    if slug:
        return slug
    repo_name = Path(repo_path).expanduser().resolve().name
    slug = _slugify(repo_name)
    return slug or "project"


def load_agents_template() -> str:
    """Load the generated AGENTS.md template from disk."""

    template_path = _TEMPLATES_DIR / "agents_md.md.j2"
    if not template_path.is_file():
        raise ScaffoldError(f"Missing scaffold template: {template_path}")
    return template_path.read_text(encoding="utf-8")


LAYOUT_START = "<!-- foreman:layout -->"
LAYOUT_END = "<!-- /foreman:layout -->"


@dataclass(frozen=True, slots=True)
class DetectedStack:
    """One language or build stack detected in a repository.

    ``test_command`` is what the stack's tests are run with. ``unsure`` is
    empty when Foreman stands behind that command, and otherwise says why it
    does not: the command is then a suggestion for a person, never the
    project's ``test_command`` (FOR-236).
    """

    name: str
    source_hint: str
    test_hint: str
    test_command: str
    unsure: str = ""

    @property
    def certain(self) -> bool:
        return not self.unsure


_DOTNET_SOLUTIONS = ("*.sln", "*.slnx")
_DOTNET_PROJECTS = ("*.csproj", "*.fsproj", "*.vbproj")


def _found(root: Path, patterns: tuple[str, ...], *, below: bool = False) -> list[Path]:
    prefix = "*/" if below else ""
    return sorted(
        path for pattern in patterns for path in root.glob(prefix + pattern) if path.is_file()
    )


def _has_dotnet_files(root: Path) -> bool:
    patterns = (*_DOTNET_SOLUTIONS, *_DOTNET_PROJECTS)
    return bool(_found(root, patterns) or _found(root, patterns, below=True))


def _dotnet_test_command(root: Path) -> tuple[str, str]:
    """The .NET test command for ``root`` and, when it is only a guess, why.

    ``dotnet test`` needs one solution or project file where it runs. With
    none at the root it fails, so a single solution one folder down is named
    by its path, and anything less clear is left to a person.
    """

    solutions = _found(root, _DOTNET_SOLUTIONS)
    if len(solutions) == 1:
        return "dotnet test", ""
    if len(solutions) > 1:
        return "dotnet test <solution>", "there is more than one solution file at the root"
    projects = _found(root, _DOTNET_PROJECTS)
    if len(projects) == 1:
        return "dotnet test", ""
    if len(projects) > 1:
        return "dotnet test <project>", "there is more than one project file at the root"
    below = _found(root, _DOTNET_SOLUTIONS, below=True)
    if len(below) == 1:
        return f"dotnet test {shlex.quote(below[0].relative_to(root).as_posix())}", ""
    return (
        "dotnet test <path to the solution or test project>",
        "there is no solution or project file at the root to run `dotnet test` on",
    )


def _npm_test_command(package_json: Path, npm: str, where: str) -> tuple[str, str]:
    """The npm test command for one ``package.json`` and, when it is a guess, why.

    A ``package.json`` is no proof of tests: one kept for tooling has no
    ``test`` script, or the stub ``npm init`` writes, which exits 1. ``--run``
    is vitest's flag (run once, do not watch) and is passed to vitest only.
    """

    try:
        scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts")
    except (OSError, ValueError, AttributeError):
        return f"{npm} test", f"`{where}` could not be read"
    script = scripts.get("test") if isinstance(scripts, dict) else None
    if not isinstance(script, str) or not script.strip():
        return f"{npm} test", f"`{where}` has no `test` script"
    if "no test specified" in script:
        return f"{npm} test", f"the `test` script in `{where}` is npm's placeholder"
    words = script.split()
    if any(Path(word).name == "vitest" for word in words) and not {"run", "--run"} & set(words):
        return f"{npm} test -- --run", ""
    return f"{npm} test", ""


def detect_repo_layouts(repo_path: str | Path) -> tuple[DetectedStack, ...]:
    """Inspect ``repo_path`` without changing anything and return detected stacks."""

    root = Path(repo_path).expanduser().resolve()
    if not root.exists():
        return ()

    stacks: list[DetectedStack] = []
    if (
        (root / "pyproject.toml").is_file()
        or (root / "setup.py").is_file()
        or (root / "setup.cfg").is_file()
    ):
        src = "src/" if (root / "src").is_dir() else "top-level package directory"
        cmd = (
            "./venv/bin/python -m pytest tests -q"
            if (root / "venv").exists()
            else "pytest tests -q"
        )
        stacks.append(
            DetectedStack(
                name="Python",
                source_hint=src,
                test_hint="tests/ grouped by component or behaviour",
                test_command=cmd,
            )
        )

    has_root_js = (root / "package.json").is_file()
    has_frontend_js = (root / "frontend" / "package.json").is_file()
    if has_root_js or has_frontend_js:
        if has_frontend_js and not has_root_js:
            js_src = "frontend/src/"
            js_tests = "frontend/src/**/*.test.{js,jsx,ts,tsx} beside the components tested"
        elif has_frontend_js and has_root_js:
            js_src = "src/ and frontend/src/"
            js_tests = "co-located *.test.{js,jsx,ts,tsx} and tests/"
        else:
            js_src = "src/"
            js_tests = "co-located *.test.{js,jsx,ts,tsx} or tests/"
        parts: list[tuple[str, str]] = []
        if has_root_js:
            parts.append(_npm_test_command(root / "package.json", "npm", "package.json"))
        if has_frontend_js:
            parts.append(
                _npm_test_command(
                    root / "frontend" / "package.json",
                    "npm --prefix frontend",
                    "frontend/package.json",
                )
            )
        # Each package.json that has tests is run; one that has none is left
        # out, and the stack is a suggestion only when none has.
        sure = [command for command, unsure in parts if not unsure]
        stacks.append(
            DetectedStack(
                name="JavaScript / TypeScript",
                source_hint=js_src,
                test_hint=js_tests,
                test_command=" && ".join(sure or [command for command, _ in parts]),
                unsure="" if sure else "; ".join(unsure for _, unsure in parts),
            )
        )

    if (root / "go.mod").is_file():
        stacks.append(
            DetectedStack(
                name="Go",
                source_hint="packages by area (cmd/, internal/, pkg/)",
                test_hint="*_test.go beside the code under test",
                test_command="go test ./...",
            )
        )

    if (root / "Cargo.toml").is_file():
        stacks.append(
            DetectedStack(
                name="Rust",
                source_hint="src/",
                test_hint="unit tests inside src/ modules; integration tests in tests/",
                test_command="cargo test",
            )
        )

    if _has_dotnet_files(root):
        dotnet_cmd, dotnet_unsure = _dotnet_test_command(root)
        stacks.append(
            DetectedStack(
                name="C# / .NET",
                source_hint="<Project>/ project folders referenced by the solution (.sln/.csproj)",
                test_hint="<Project>.Tests/ (*Tests.cs)",
                test_command=dotnet_cmd,
                unsure=dotnet_unsure,
            )
        )

    return tuple(stacks)


def detected_test_command(stacks: tuple[DetectedStack, ...]) -> str:
    """The test command of the stacks Foreman is sure of, one after the other.

    A stack whose command is a guess from a marker file is left out: the
    result becomes the project's enforced ``test_command``, and a command
    that cannot pass fails every task (FOR-236). Empty for none.
    """

    return " && ".join(stack.test_command for stack in stacks if stack.certain)


def suggested_test_commands(stacks: tuple[DetectedStack, ...]) -> tuple[str, ...]:
    """What was detected and not written as the test command, one entry a stack."""

    return tuple(
        f"`{stack.test_command}` ({stack.name}: {stack.unsure})"
        for stack in stacks
        if not stack.certain
    )


def default_test_command(repo_path: str | Path) -> str:
    """The test command a new project at ``repo_path`` starts with.

    Taken from the stacks found in the repository that Foreman is sure how
    to test; a repository with none (empty, documents only, a stack Foreman
    does not know, or only marker files that do not say how its tests run)
    gets none, so no project is given a command written for another language
    (FOR-F1) or one that cannot pass (FOR-236).
    """

    return detected_test_command(detect_repo_layouts(repo_path)) or DEFAULT_TEST_COMMAND


def render_environment_block(
    repo_path: str | Path | None = None,
    *,
    stacks: tuple[DetectedStack, ...] | None = None,
) -> str:
    """The AGENTS.md environment rules: Python's virtualenv only for a Python project."""

    detected = (
        stacks
        if stacks is not None
        else (detect_repo_layouts(repo_path) if repo_path is not None else ())
    )
    if not any(stack.name == "Python" for stack in detected):
        return ""
    root = Path(repo_path).expanduser().resolve() if repo_path is not None else None
    if root is not None and (root / "venv").exists():
        rules = ["- Use `./venv/bin/python` and `./venv/bin/pip`", "- Never use system Python"]
    else:
        rules = ["- Use the project's virtual environment; never use system Python"]
    return "\n".join(["## Environment", "", *rules, "", ""])


def _render_testing_rule(test_command: str, stacks: tuple[DetectedStack, ...] = ()) -> str:
    if test_command.strip():
        return f"- Run `{test_command.strip()}` before marking work complete"
    rule = (
        "- No test command is set yet: the project's `test_command` setting is empty, "
        "and a task waits at its test step for a person until there is one. "
        "Add one (`foreman config <project> --set test_command=...`) once there are tests"
    )
    suggested = suggested_test_commands(stacks)
    if suggested:
        rule += "\n- Detected, as a suggestion only: " + "; ".join(suggested)
    return rule


def render_layout_block(
    repo_path: str | Path | None = None,
    *,
    test_command: str = "",
    stacks: tuple[DetectedStack, ...] | None = None,
) -> str:
    """Render the marked layout section for AGENTS.md (ADR-0040 item 10)."""

    detected = (
        stacks
        if stacks is not None
        else (detect_repo_layouts(repo_path) if repo_path is not None else ())
    )
    lines = [LAYOUT_START, "## Code and Test Layout", ""]
    if detected:
        for stack in detected:
            run = (
                f"run `{stack.test_command}`"
                if stack.certain
                else f"suggested test command `{stack.test_command}`, not checked ({stack.unsure})"
            )
            lines.append(
                f"- **{stack.name}**: code in `{stack.source_hint}`; "
                f"tests in `{stack.test_hint}`; {run}"
            )
    else:
        cmd_note = (
            f" (configured test command: `{test_command}`)"
            if test_command.strip()
            else " (no test command is configured)"
        )
        lines.append(
            "- No language stack marker was detected at initialization. Document source "
            f"directories, test directories (grouped by component or behaviour), and the "
            f"test command here once added{cmd_note}."
        )
    lines.extend(["", LAYOUT_END])
    return "\n".join(lines)


def _render_adr_readme(project_name: str) -> str:
    return (
        f"# ADRs\n\n"
        f"Architectural Decision Records for {project_name} belong in this directory.\n\n"
        "Create one as `docs/adr/new-<slug>.md` with `# ADR-XXXX: <Title>` and a "
        "`- Status: accepted` line; Foreman numbers it on merge and maintains the index below.\n"
        "Refer to it by that path in documents, and in code as `ADR <slug>`: the merge does not "
        "rewrite code.\n\n"
        f"{ADR_INDEX_MARKER}\n\n"
        "## Index\n\n"
        "| ADR | Title | Status |\n"
        "|---|---|---|\n"
    )


def _render_changes_readme() -> str:
    return (
        "# Change files\n\n"
        "Describe each change in `changes/<task key>.md` (a short title line followed by bullets).\n"
        "Foreman folds these into `CHANGELOG.md` and removes them when a sprint finishes.\n"
    )


def _render_architecture_md(
    *, project_name: str, spec_path: str, stacks: tuple[DetectedStack, ...]
) -> str:
    lines = [
        f"# Architecture — {project_name}",
        "",
        f"- **Spec:** `{spec_path}`",
        "",
        "## Stack and Layout",
        "",
    ]
    if stacks:
        for stack in stacks:
            lines.append(
                f"- **{stack.name}**: `{stack.source_hint}` (tests: `{stack.test_hint}`)"
            )
    else:
        lines.append("- Initial repository scaffold; update as modules and test suites land.")
    lines.append("")
    return "\n".join(lines)


def render_agents_md(
    *,
    project_name: str,
    spec_path: str,
    default_branch: str,
    test_command: str,
    layout_block: str | None = None,
    repo_path: str | Path | None = None,
    stacks: tuple[DetectedStack, ...] | None = None,
) -> str:
    """Render the generated AGENTS.md content."""

    template = load_agents_template()
    resolved_layout = (
        layout_block
        if layout_block is not None
        else render_layout_block(repo_path, test_command=test_command, stacks=stacks)
    )
    return template.format_map(
        {
            "project_name": project_name,
            "spec_path": spec_path,
            "default_branch": default_branch,
            "testing_rule": _render_testing_rule(
                test_command,
                stacks
                if stacks is not None
                else (detect_repo_layouts(repo_path) if repo_path is not None else ()),
            ),
            "environment_block": render_environment_block(repo_path, stacks=stacks),
            "completion_marker": "TASK_COMPLETE",
            "context_dir": DEFAULT_CONTEXT_DIR,
            "layout_block": resolved_layout,
        }
    ).rstrip() + os.linesep


def _ensure_directory(path: Path) -> ArtifactAction:
    if path.is_dir():
        return "unchanged"
    path.mkdir(parents=True, exist_ok=True)
    return "created"


def _ensure_file_if_absent(path: Path, content: str) -> ArtifactAction:
    if path.exists():
        return "unchanged"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return "created"


def _ensure_gitignore_entry(path: Path) -> ArtifactAction:
    entries = (f"{DEFAULT_CONTEXT_DIR}/",)
    if not path.exists():
        path.write_text("".join(f"{entry}\n" for entry in entries), encoding="utf-8")
        return "created"

    existing_lines = path.read_text(encoding="utf-8").splitlines()
    normalized = {line.strip() for line in existing_lines}
    missing_entries = [
        entry
        for entry in entries
        if entry not in normalized and entry.rstrip("/") not in normalized
    ]
    if not missing_entries:
        return "unchanged"

    text = path.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        text = f"{text}\n"
    additions = "".join(f"{entry}\n" for entry in missing_entries)
    text = f"{text}{additions}"
    path.write_text(text, encoding="utf-8")
    return "updated"


def _ensure_agents_file(
    path: Path,
    *,
    project_name: str,
    spec_path: str,
    default_branch: str,
    test_command: str,
    layout_block: str | None = None,
    repo_path: Path | None = None,
    stacks: tuple[DetectedStack, ...] | None = None,
) -> ArtifactAction:
    if path.exists():
        return "unchanged"
    content = render_agents_md(
        project_name=project_name,
        spec_path=spec_path,
        default_branch=default_branch,
        test_command=test_command,
        layout_block=layout_block,
        repo_path=repo_path,
        stacks=stacks,
    )
    path.write_text(content, encoding="utf-8")
    return "created"


def _reference_path(repo_root: Path, target_path: Path) -> str:
    try:
        return str(target_path.relative_to(repo_root))
    except ValueError:
        return str(target_path)


def _slugify(value: str) -> str:
    lowered = value.strip().lower()
    return re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
