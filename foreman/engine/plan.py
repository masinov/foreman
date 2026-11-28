"""The plan a planner step writes: criteria, how each is checked, expected files (ADR-0041 section 2).

The planner role declares a record of kind ``plan`` (``foreman/data/roles/planner.toml``).
Foreman checks its shape like any record (``definitions.records``); this module adds
what a shape cannot say, writes the words later prompts and the task page show, and
applies a finished plan to the task:

- A task with no acceptance criteria gets the plan's, so ``no_criteria`` stops holding.
- A task that had criteria keeps them as written. The plan adds a criterion only
  when it marks it ``added``, which the planner does when the filer's list left
  something the task needs unchecked.
- The expected files stay with the plan's run: the plan is read back from it, the
  planner's reasoning never is.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from ..domain.models import Run, Task
from .verdict import criteria_items, same_criterion

#: The kind of record the planner role declares.
PLAN_KIND = "plan"
#: The event a finished plan is recorded with.
PLAN_EVENT = "engine.plan_recorded"
#: How a criterion is checked: a test, a command, or the reviewer's judgement.
CHECK_KINDS = ("test", "command", "judgement")
#: A check that is a thing to run; the others are a reviewer's reading.
_RUNNABLE = ("test", "command")


def check_plan(fields: Mapping[str, Any]) -> list[str]:
    """What a well-formed record's shape cannot say, in words: empty when the plan is usable."""

    criteria = fields.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        return ["`criteria` lists no criterion: a plan states at least one"]
    problems: list[str] = []
    paths = [str(entry.get("path") or "").strip() for entry in fields.get("expected_files") or []]
    for path in paths:
        if path.startswith(("/", "~")) or ".." in path.split("/"):
            problems.append(f"`expected_files` path {path!r} must be relative to the repository")
    return problems


@dataclass(frozen=True, slots=True)
class PlanSummary:
    """What a plan holds, counted, and what it did to the task's criteria."""

    criteria: int
    checks: int
    expected_files: int
    #: The criteria the plan appended to a task that had its own.
    added: tuple[str, ...] = ()
    #: Whether the task had no criteria before and took the plan's.
    set_criteria: bool = False

    @property
    def line(self) -> str:
        """The Activity's words: "Planned: 4 criteria, 3 checks, 5 expected files"."""

        return (
            f"Planned: {_count(self.criteria, 'criterion', 'criteria')}, "
            f"{_count(self.checks, 'check')}, {_count(self.expected_files, 'expected file')}"
        )

    def payload(self, *, step: str) -> dict[str, Any]:
        return {
            "step": step,
            "criteria": self.criteria,
            "checks": self.checks,
            "expected_files": self.expected_files,
            "set_criteria": self.set_criteria,
            "added": list(self.added),
        }


def _count(number: int, singular: str, plural: str | None = None) -> str:
    return f"{number} {singular if number == 1 else plural or singular + 's'}"


def summarize(fields: Mapping[str, Any]) -> PlanSummary:
    criteria = [e for e in fields.get("criteria") or [] if isinstance(e, Mapping)]
    return PlanSummary(
        criteria=len(criteria),
        checks=sum(1 for entry in criteria if entry.get("check") in _RUNNABLE),
        expected_files=len(fields.get("expected_files") or []),
    )


def apply_plan(task: Task, fields: Mapping[str, Any]) -> PlanSummary:
    """Set the task's acceptance criteria from a plan; ``task`` is changed in place."""

    summary = summarize(fields)
    planned = [str(e.get("criterion") or "").strip() for e in fields.get("criteria") or []]
    own = criteria_items(task.acceptance_criteria)
    if not own:
        task.acceptance_criteria = "\n".join(f"- {text}" for text in planned if text)
        return replace(summary, set_criteria=True)
    added = [
        str(entry.get("criterion") or "").strip()
        for entry in fields.get("criteria") or []
        if entry.get("added") is True
        and str(entry.get("criterion") or "").strip()
        and not any(same_criterion(str(entry["criterion"]), item) for item in own)
    ]
    if added:
        kept = (task.acceptance_criteria or "").rstrip()
        task.acceptance_criteria = kept + "".join(f"\n- {text}" for text in added)
    return replace(summary, added=tuple(added))


def plan_fields(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The fields of a stored plan record, or None when it is not one."""

    if not record or record.get("kind") != PLAN_KIND or not isinstance(record.get("fields"), dict):
        return None
    return record["fields"]


def latest_plan(runs: Sequence[Run]) -> tuple[Run, dict[str, Any]] | None:
    """The newest completed planner run's plan among ``runs`` (oldest first)."""

    for run in reversed(runs):
        fields = plan_fields(run.record) if run.status == "completed" else None
        if fields is not None:
            return run, fields
    return None


_CHECK_WORDS = {"test": "test", "command": "command", "judgement": "the reviewer's judgement"}


def plan_text(fields: Mapping[str, Any] | None) -> str:
    """The plan as the developer and the reviewer are given it: checks and expected files.

    The planner's own summary and reasoning are left out: another mind's
    reasoning is never an input (ADR-0040 principle 3).
    """

    if not fields:
        return ""
    parts = ["### The plan (written by the planner before the developer started)"]
    parts.append("#### Criteria and how each is checked")
    for number, entry in enumerate(fields.get("criteria") or [], start=1):
        kind = _CHECK_WORDS.get(str(entry.get("check")), str(entry.get("check") or ""))
        parts.append(
            f"{number}. {str(entry.get('criterion') or '').strip()}\n"
            f"   - Checked by: {kind}: {str(entry.get('how') or '').strip()}"
        )
    parts.append("#### Expected files, and why each will change")
    files = [e for e in fields.get("expected_files") or [] if isinstance(e, Mapping)]
    parts.append(
        "\n".join(f"- `{e.get('path')}`: {str(e.get('why') or '').strip()}" for e in files)
        if files
        else "None named."
    )
    return "\n\n".join(parts)


def plan_payload(runs: Sequence[Run]) -> dict[str, Any] | None:
    """The plan for the task page: criteria with their checks, and expected files."""

    found = latest_plan(runs)
    if found is None:
        return None
    run, fields = found
    return {
        "run_id": run.id,
        "step": run.workflow_step,
        "completed_at": run.completed_at,
        "summary": str(fields.get("summary") or "").strip(),
        "criteria": [
            {
                "criterion": str(e.get("criterion") or "").strip(),
                "check": e.get("check"),
                "how": str(e.get("how") or "").strip(),
                "added": e.get("added") is True,
            }
            for e in fields.get("criteria") or []
            if isinstance(e, Mapping)
        ],
        "expected_files": [
            {"path": str(e.get("path") or "").strip(), "why": str(e.get("why") or "").strip()}
            for e in fields.get("expected_files") or []
            if isinstance(e, Mapping)
        ],
    }
