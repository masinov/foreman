"""Repository scaffold generation helpers for Foreman."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import re
from typing import Any, Literal

from ..domain.errors import ForemanError
from ..data import TEMPLATES_DIR
from .adrs import MARKER as ADR_INDEX_MARKER

_TEMPLATES_DIR = TEMPLATES_DIR
DEFAULT_CONTEXT_DIR = ".foreman"
DEFAULT_DB_FILENAME = ".foreman.db"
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
    """One language or build stack detected in a repository."""

    name: str
    source_hint: str
    test_hint: str
    test_command: str


def _has_dotnet_files(root: Path) -> bool:
    patterns = ("*.sln", "*.csproj", "*/*.sln", "*/*.csproj")
    return any(next(root.glob(pattern), None) is not None for pattern in patterns)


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
            js_cmd = "npm --prefix frontend test -- --run"
        elif has_frontend_js and has_root_js:
            js_src = "src/ and frontend/src/"
            js_tests = "co-located *.test.{js,jsx,ts,tsx} and tests/"
            js_cmd = "npm test -- --run && npm --prefix frontend test -- --run"
        else:
            js_src = "src/"
            js_tests = "co-located *.test.{js,jsx,ts,tsx} or tests/"
            js_cmd = "npm test -- --run"
        stacks.append(
            DetectedStack(
                name="JavaScript / TypeScript",
                source_hint=js_src,
                test_hint=js_tests,
                test_command=js_cmd,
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
        stacks.append(
            DetectedStack(
                name="C# / .NET",
                source_hint="<Project>/ project folders referenced by the solution (.sln/.csproj)",
                test_hint="<Project>.Tests/ (*Tests.cs)",
                test_command="dotnet test",
            )
        )

    return tuple(stacks)


def detected_test_command(stacks: tuple[DetectedStack, ...]) -> str:
    """The test command of the detected stacks, run one after the other; empty for none."""

    return " && ".join(stack.test_command for stack in stacks)


def default_test_command(repo_path: str | Path) -> str:
    """The test command a new project at ``repo_path`` starts with.

    Taken from the stacks found in the repository; a repository with none
    (empty, documents only, or a stack Foreman does not know) gets none, so
    no project is given a command written for another language (FOR-F1).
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


def _render_testing_rule(test_command: str) -> str:
    if test_command.strip():
        return f"- Run `{test_command.strip()}` before marking work complete"
    return (
        "- No test command is set yet: the project's `test_command` setting is empty. "
        "Add one (`foreman config <project> --set test_command=...`) once there are tests"
    )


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
            lines.append(
                f"- **{stack.name}**: code in `{stack.source_hint}`; "
                f"tests in `{stack.test_hint}`; run `{stack.test_command}`"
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
        "`- Status: accepted` line; Foreman numbers it on merge and maintains the index below.\n\n"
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
            "testing_rule": _render_testing_rule(test_command),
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
    entries = (
        f"{DEFAULT_CONTEXT_DIR}/",
        DEFAULT_DB_FILENAME,
        f"{DEFAULT_DB_FILENAME}-wal",
        f"{DEFAULT_DB_FILENAME}-shm",
    )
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
