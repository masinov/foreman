"""Findings (ADR-0045): what is believed to be wrong, and its worked-out state.

A finding is a record of its own, not a task. Only its decision is stored:
none, ``accepted`` into a task, ``duplicate`` of another finding, or
``declined`` with a reason. The state shown everywhere is worked out by
:func:`finding_state` from the decision and, when accepted, from its task and
whether that task's merge was recorded (``engine.merge``). There is no state
column and no second copy of the rule: the CLI, the API and the dashboard all
read the state this module computes.

Nothing here reads the database.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

#: Severities, with the reviewers' meanings (ADR-0045 section 1).
SEVERITIES: tuple[str, ...] = ("S1", "S2", "S3", "S4")

#: Where a finding came from.
FINDING_SOURCES: tuple[str, ...] = ("agent", "review", "person")

#: The decisions a person can take; ``None`` is no decision yet.
FINDING_DECISIONS: tuple[str, ...] = ("accepted", "duplicate", "declined")

# The states of section 3's table.
OPEN = "open"
BEING_FIXED = "being_fixed"
FIXED = "fixed"
CLOSED_BY_HAND = "closed_by_hand"
OPEN_AGAIN = "open_again"
DECLINED = "declined"

FINDING_STATES: tuple[str, ...] = (OPEN, BEING_FIXED, FIXED, CLOSED_BY_HAND, OPEN_AGAIN, DECLINED)

#: How each state is written for a person.
STATE_WORDS: dict[str, str] = {
    OPEN: "open",
    BEING_FIXED: "being fixed",
    FIXED: "fixed",
    CLOSED_BY_HAND: "closed by hand",
    OPEN_AGAIN: "open again",
    DECLINED: "declined",
}

#: States in which a person may still decide (accept, mark duplicate, decline).
UNDECIDED_STATES: frozenset[str] = frozenset({OPEN, OPEN_AGAIN})

#: States after which a new report of the same defect is a finding that came back.
RESOLVED_STATES: frozenset[str] = frozenset({FIXED, CLOSED_BY_HAND})

#: Task statuses that mean the fix was dropped: the finding is open again.
_DROPPED_TASK_STATUSES: frozenset[str] = frozenset({"cancelled", "declined"})

#: ``FOR-F12``: a task key's prefix, ``-F`` and a number. A task key is the
#: prefix and a number alone (``FOR-12``), and a prefix is letters and
#: digits, so the two never match each other.
FINDING_KEY_PATTERN = re.compile(r"^[A-Za-z0-9]+-F\d+$")


@dataclass(slots=True)
class Finding:
    """One finding: what was reported, and the decision a person took.

    ``found_task_id``, ``found_run_id`` and ``task_id`` are links, not
    foreign keys: the task or run they name may have been deleted or pruned,
    and every read copes. ``duplicate_of`` names a finding of the same
    project that is not itself a duplicate. ``recurrence_of`` names the
    fixed (or closed by hand) finding this one is a return of.
    """

    id: str
    project_id: str
    finding_key: str
    title: str
    severity: str
    source: str
    reported_by: str
    match_key: str
    created_at: str
    detail: str | None = None
    evidence: str | None = None
    path: str | None = None
    found_task_id: str | None = None
    found_run_id: str | None = None
    found_commit: str | None = None
    recurrence_of: str | None = None
    decision: str | None = None
    task_id: str | None = None
    duplicate_of: str | None = None
    decline_reason: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None


@dataclass(frozen=True, slots=True)
class TaskFacts:
    """What a finding's state needs of a task: its status, and whether it merged."""

    status: str
    merged: bool


def accepted_state(task: TaskFacts | None) -> str:
    """The state of a finding accepted into a task with these facts (``None``: gone)."""

    if task is None or task.status in _DROPPED_TASK_STATUSES:
        return OPEN_AGAIN
    if task.status == "done":
        return FIXED if task.merged else CLOSED_BY_HAND
    return BEING_FIXED


def finding_state(
    finding: Finding,
    tasks: Mapping[str, TaskFacts],
    findings: Mapping[str, Finding] | None = None,
) -> str:
    """Work out a finding's state (ADR-0045 section 3's table).

    ``tasks`` holds the facts of the tasks findings were accepted into, by
    id; a task missing from it was deleted. ``findings`` holds the findings
    duplicates name, by id: a duplicate has the state of the finding it
    repeats. A duplicate whose original is missing (it never should be) is
    open, so it is not lost.
    """

    seen: set[str] = set()
    current = finding
    while current.decision == "duplicate":
        seen.add(current.id)
        original = (findings or {}).get(current.duplicate_of or "")
        if original is None or original.id in seen:
            return OPEN
        current = original
    if current.decision is None:
        return OPEN
    if current.decision == "declined":
        return DECLINED
    return accepted_state(tasks.get(current.task_id or ""))


def normalize_title(title: str) -> str:
    """A title with case, spacing and punctuation evened out, for matching repeats."""

    text = unicodedata.normalize("NFKC", title or "").casefold()
    text = re.sub(r"[\W_]+", " ", text)
    return " ".join(text.split())


_LINE_SUFFIX = re.compile(r"(?:#L\d+(?:-L?\d+)?|(?::\d+){1,2}|\(\d+(?:,\d+)?\))$")


def path_without_line(path: str | None) -> str:
    """A path without its line (and column) number: ``a.py:12:3`` and ``a.py#L12`` are ``a.py``."""

    text = (path or "").strip()
    previous = None
    while previous != text:
        previous = text
        text = _LINE_SUFFIX.sub("", text).strip()
    return text.replace("\\", "/")


def match_key(path: str | None, title: str) -> str:
    """What an exact repeat matches on, within one project (section 4)."""

    return f"{path_without_line(path)}\n{normalize_title(title)}"


def is_finding_key(text: str) -> bool:
    """True when ``text`` has the shape of a finding's key (``FOR-F12``)."""

    return bool(FINDING_KEY_PATTERN.match((text or "").strip()))


def criteria_for(findings: list[Finding]) -> str:
    """A fix task's criteria: per finding, the defect is gone and a check proves it."""

    lines: list[str] = []
    for finding in findings:
        lines.append(f"- {finding.finding_key}: {finding.title} no longer occurs.")
        lines.append(
            f"- {finding.finding_key}: a check that fails without the fix passes with it."
        )
    return "\n".join(lines)


def description_for(findings: list[Finding]) -> str:
    """A fix task's description: the findings it fixes, with what was reported."""

    parts: list[str] = ["Fixes the findings below (ADR-0045). Reproduce each before fixing it."]
    for finding in findings:
        where = f" in `{finding.path}`" if finding.path else ""
        parts.append(f"\n## {finding.finding_key} ({finding.severity}): {finding.title}{where}")
        if finding.detail:
            parts.append(finding.detail)
        if finding.evidence:
            parts.append(f"Evidence: {finding.evidence}")
    return "\n".join(parts)
