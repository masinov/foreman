"""Nothing reads the project's workflow for a task: it reads the task's (ADR-0053 decision 1).

A task keeps the workflow it started with, and every reader of it goes
through ``definitions/task_workflow.py``. This guard reads the package's
source: a ``workflow_id`` is read only where the subject is the project
itself (its settings, its page, saving a definition it uses, its context
header), each place named here with why. A new read fails this test: a
reader of a task's workflow calls ``task_workflow`` instead, and a reader
that is truly about the project is added here with its reason.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "foreman"

#: Where a ``workflow_id`` is read, how many times, and why it is not a task's workflow.
ALLOWED: dict[str, tuple[int, str]] = {
    "definitions/task_workflow.py": (
        3,
        "the one place: the project's workflow is what a task's first step pins when the "
        "task names none and no rule matches, and what a task given it is compared with",
    ),
    "definitions/workflow_choice.py": (
        2,
        "the workflows a project's next tasks may run through, its own among them: what saving or removing a definition checks",
    ),
    "definitions/usable.py": (
        2,
        "the project's workflow and its active sprint's, among those that must be usable before any task runs",
    ),
    "engine/orchestrator/base.py": (1, "the project's workflow is checked before any of its tasks runs"),
    "mutations/projects.py": (1, "setting the project's workflow"),
    "mutations/resources.py": (1, "whether the project's steps need a resource that is removed"),
    "store/projects.py": (1, "the project's own record"),
    "api/routers/projects.py": (1, "a project created through the API names its workflow"),
    "cli/projects.py": (
        7,
        "a project's registration, its page, its step time limits and the workflow its rules "
        "fall back to",
    ),
    "services/definitions.py": (2, "the project's workflow, as the API shows it"),
    "services/definition_forms.py": (1, "which people's projects use a workflow being edited"),
    "services/projects.py": (4, "the project's payloads"),
    "services/reports.py": (2, "the project's payloads"),
    "services/workspace.py": (1, "the project's payload"),
    "repo/context.py": (2, "the sprint's and the project's context header"),
    "manager/agent.py": (1, "the project's header for the manager"),
}

#: Reads of an instance's own ``workflow_id``: the pinned workflow, not the project's.
INSTANCE_NAMES = {"instance", "self", "choice"}


def _reads() -> Counter[str]:
    reads: Counter[str] = Counter()
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "workflow_id"
                and isinstance(node.ctx, ast.Load)
                and ast.unparse(node.value) not in INSTANCE_NAMES
            ):
                reads[path.relative_to(PACKAGE).as_posix()] += 1
    return reads


def test_nothing_reads_the_projects_workflow_for_a_task() -> None:
    reads = _reads()
    unexpected = {
        path: count
        for path, count in reads.items()
        if count != ALLOWED.get(path, (0, ""))[0]
    }
    assert not unexpected, (
        "A workflow_id is read where it was not before: a task's workflow is read through "
        "foreman.definitions.task_workflow.task_workflow (ADR-0053 decision 1). A read that "
        f"is about the project itself is added to ALLOWED with its reason. Found: {unexpected}"
    )
    gone = sorted(path for path in ALLOWED if path not in reads)
    assert not gone, f"Allowed reads that are no longer there; take them out of ALLOWED: {gone}"
