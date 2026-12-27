"""Fixed inputs for a step's prompt, to hold its text to what it was (FOR-274).

Each scenario gives :class:`foreman.engine.prompts.PromptBuilder` the same
role, project, task, history and repository every time, with no database and
no git: the text it renders is compared, character for character, with the
text the builder rendered for the same inputs before its parts were named
(``tests/data/prompts_before/``, written by the code of FOR-273's merge).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from foreman.definitions.roles import load_roles
from foreman.domain.frozen import Frozen
from foreman.domain.models import CompletionEvidence, Event, Project, Run, Task
from foreman.domain.rests_on import DocumentRef
from foreman.engine.prompts import PromptBuilder
from foreman.history.plans import PLAN_EVENT
from foreman.repo.context import ProjectContextProjection

BEFORE = Path(__file__).resolve().parent / "data" / "prompts_before"

AGENTS_MD = "# Rules\n\nUse `./venv/bin/python` for everything.\n"
WHEN = "2026-12-08T10:00:00Z"


@dataclass
class FakeStore:
    """The reads the prompt builder makes of a store, from lists."""

    runs: list[Run] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)

    def list_runs(self, task_id: str | None = None, **_: Any) -> list[Run]:
        return list(self.runs)

    def list_events(self, task_id: str | None = None, **_: Any) -> list[Event]:
        return list(self.events)

    def facts(self, owner_id: str, **_: Any) -> list[Any]:
        return []


class _NoWrites:
    def save(self, task: Task) -> None:  # noqa: D401 - a write the scenario does not keep
        return None


def _run(run_id: str, role: str, step: str, *, detail: str = "", record: dict | None = None) -> Run:
    return Run(
        id=run_id, task_id="task-1", project_id="project-1", role_id=role, workflow_step=step,
        agent_backend="claude_code", status="completed", outcome="done", outcome_detail=detail,
        record=record, started_at=WHEN, completed_at=WHEN, created_at=WHEN,
    )


PLAN_RECORD = {
    "kind": "plan",
    "fields": {
        "summary": "Not shown to anyone.",
        "criteria": [
            {"criterion": "The queue keeps its order.", "check": "test", "how": "tests/test_queue.py"},
            {"criterion": "It is documented.", "check": "judgement", "how": "Read the guide."},
        ],
        "expected_files": [{"path": "foreman/queue.py", "why": "The queue itself."}],
    },
}

REPORT_RECORD = {
    "kind": "developer_report",
    "fields": {
        "summary": "Built the queue.",
        "criteria": [{"criterion": "The queue keeps its order.", "verification": "pytest", "verified": True}],
        "not_verified": [],
        "beyond_task": [],
        "docs_touched": ["docs/guide/queue.md"],
        "follow_ups": [],
    },
}


def _project(repo: Path) -> Project:
    return Project(
        id="project-1", name="Scenario", repo_path=str(repo), spec_path="docs/spec.md",
        workflow_id="development", default_branch="main",
        settings={"test_command": "./venv/bin/python -m pytest -q"},
        created_at=WHEN, updated_at=WHEN,
    )


def _task(**changes: Any) -> Task:
    task = Task(
        id="task-1", sprint_id="sprint-1", project_id="project-1", title="Build the queue",
        description="A persistent queue of tasks.", status="in_progress", task_type="feature",
        priority=1, order_index=1, acceptance_criteria="- The queue keeps its order.\n- It is documented.",
        branch_name=None, created_at=WHEN,
    )
    for name, value in changes.items():
        setattr(task, name, value)
    return task


def _evidence(task: Task, project: Project) -> CompletionEvidence:
    return CompletionEvidence(
        task_id=task.id, task_title=task.title, acceptance_criteria=task.acceptance_criteria or "",
        criteria_count=2, criteria_addressed=1, changed_files=("foreman/queue.py",),
        branch_diff_stat=" foreman/queue.py | 10 +++++", builtin_test_result="passed",
        builtin_test_passed=True, built_at=WHEN, test_command="pytest",
    )


@dataclass(frozen=True)
class Scenario:
    name: str
    role: str
    carried: str | None
    task: dict[str, Any]
    runs: tuple[Run, ...] = ()
    events: tuple[Event, ...] = ()
    freezes: bool = False


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("developer-first", "developer", None, {}),
    Scenario(
        "developer-feedback-documents-plan",
        "developer",
        "The reviewer asks for a test of the order.",
        {
            "rests_on": [DocumentRef(path="docs/adr/ADR-0001.md", heading="Decision", commit="a" * 40)],
            "frozen": Frozen(files=("tests/test_queue.py",)),
        },
        runs=(
            _run("run-plan", "planner", "plan", detail="Planned.", record=PLAN_RECORD),
            _run("run-dev", "developer", "develop", detail="Built it.", record=REPORT_RECORD),
            _run("run-review", "code_reviewer", "review", detail="The reviewer asks for a test of the order."),
        ),
        events=(
            Event(
                id="event-plan", run_id="run-plan", task_id="task-1", project_id="project-1",
                event_type=PLAN_EVENT, timestamp=WHEN, role_id="planner",
                payload={"plan_run_id": "run-plan"},
            ),
        ),
    ),
    Scenario(
        "reviewer-with-evidence",
        "code_reviewer",
        None,
        {"branch_name": "feat/queue"},
        runs=(_run("run-dev", "developer", "develop", detail="Built it.", record=REPORT_RECORD),),
    ),
    Scenario("planner", "planner", None, {}),
)


def inputs(scenario: Scenario, repo: Path) -> dict[str, Any]:
    """Everything ``PromptBuilder.build`` is called with for ``scenario``."""

    repo.mkdir(parents=True, exist_ok=True)
    (repo / "AGENTS.md").write_text(AGENTS_MD, encoding="utf-8")
    roles = load_roles(BEFORE / "roles")
    store = FakeStore(list(scenario.runs), list(scenario.events))
    prompts = PromptBuilder(store, evidence=None, tasks=_NoWrites(), build_evidence=_evidence)  # type: ignore[arg-type]
    projection = ProjectContextProjection(
        context_path=repo / ".foreman" / "context.md",
        status_path=repo / ".foreman" / "status.md",
        context_markdown="# Sprint Context\n\nThe sprint of the scenario.",
        status_markdown="# Project Status\n\nAll well.",
    )
    return {
        "prompts": prompts,
        "role": roles[scenario.role],
        "project": _project(repo),
        "task": _task(**scenario.task),
        "carried": scenario.carried,
        "projection": projection,
        "freezes": scenario.freezes,
    }


def before_text(scenario: Scenario) -> str:
    return (BEFORE / f"{scenario.name}.txt").read_text(encoding="utf-8")
