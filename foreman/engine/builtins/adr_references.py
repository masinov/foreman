"""Code that names a new decision's file is sent back before it is tested or merged (ADR-0040).

The merge renames ``new-<slug>.md`` and commits without a test run, so it
rewrites documents only. The test step looks for code that names the file
before it runs the tests, and the task gets the list; the merge step looks
again, for a workflow with no test step and a branch tested before this rule.
"""

from __future__ import annotations

from ...domain.models import Project, Task
from ...domain.settings import settings_of
from ...repo.adrs import code_references
from .base import BuiltinEventRecord, BuiltinResult

EVENT = "engine.adr_references"


def refuse_code_references(
    project: Project, task: Task, commit: str, *, step_id: str
) -> BuiltinResult | None:
    """``failure`` with what to change and to what, or None when no code names a new decision's file.

    Raises ``GitError`` when git cannot say.
    """

    adr_dir = settings_of(project).adr_dir
    found = code_references(project.repo_path, commit, project.default_branch, adr_dir)
    if not found:
        return None
    lines = [f"- {ref.path}:{ref.line}: `{ref.text}` becomes `{ref.instead}`" for ref in found]
    detail = "\n".join(
        [
            f"Code names a new ADR by the file name it loses when the task merges. The merge gives "
            f"{adr_dir}/new-<slug>.md a number and rewrites the references in documents only, never "
            "in code, because the merge commit is not tested. In code, name the ADR by its slug:",
            "",
            *lines,
            "",
            f"Code that opens the file finds it as {adr_dir}/*-<slug>.md. A name that is not meant "
            "as the ADR (a test's own example) needs another name, or the ADR another slug. "
            "Commit the change; the tests run after it.",
        ]
    )
    return BuiltinResult(
        outcome="failure",
        detail=detail,
        events=(
            BuiltinEventRecord(
                event_type=EVENT,
                payload={
                    "step": step_id,
                    "branch": task.branch_name,
                    "head_sha": commit,
                    "references": [
                        {"path": ref.path, "line": ref.line, "text": ref.text, "instead": ref.instead}
                        for ref in found
                    ],
                    "detail": detail,
                },
            ),
        ),
    )
