"""The escape log (ADR-0045 section 5): whether a finding is an escape, and when it is closed.

A person names the task that let a defect in (``introduced_by``). Whether the
finding is an **escape** is worked out here, like its state, by one pure
function over facts the store reads: every recorded merge of that task
(``task_merges``, kept after retention and after the task is deleted), the
state of the task's review collecting, and which reviews already knew of the
finding. Nothing here reads the database, and nothing is stored twice.

An escape is **closed** only when its state is fixed (or closed by hand) and
its missing check is recorded as added; the rule is worked out, so a fix that
is dropped opens it again.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .findings import (
    CLOSED_BY_HAND,
    DECLINED,
    FIXED,
    Finding,
    ReviewCollection,
    one_line,
    parse_time,
)
from .models import Run

#: The six things that can have missed a defect, earliest first.
MISSED_BY: tuple[str, ...] = (
    "criteria",
    "tests",
    "review",
    "caught_by_review",
    "person",
    "no_check",
)

MISSED_BY_WORDS: dict[str, str] = {
    "criteria": "the criteria or the plan",
    "tests": "the tests",
    "review": "the review",
    "caught_by_review": "a review already caught it, in a finding that did not stop the merge",
    "person": "a person's gate",
    "no_check": "no check of that kind exists yet",
}

#: How a check was recorded as added.
CHECK_VERIFIED = "verified"
CHECK_PERSON = "person"
CHECK_KINDS: tuple[str, ...] = (CHECK_VERIFIED, CHECK_PERSON)

# Whether a finding is an escape.
ESCAPE = "escape"
NOT_ESCAPE = "not_escape"
CANNOT_TELL = "cannot_tell"

#: What an escape still waits for.
WAITS_FOR_FIX = "fix"
WAITS_FOR_CHECK = "check"

#: A finding with one of these decisions is never counted as an escape.
_NOT_COUNTED_DECISIONS: frozenset[str] = frozenset({"declined", "duplicate"})


@dataclass(frozen=True, slots=True)
class EscapeFacts:
    """What the rule needs of ``introduced_by``'s task, read by its key.

    ``merges`` is the time of every merge recorded for it. ``collection`` is
    the state of collecting its review's findings: ``"collected"``,
    ``"waiting"``, ``"failed"``, or ``None`` when it has no such record.
    ``reviews_that_saw`` holds the keys of tasks whose review reported a
    sighting of this finding (``finding.sighted`` events with source
    ``review``): a collected item can be a sighting on a finding someone else
    reported first.
    """

    merges: tuple[str, ...] = ()
    collection: str | None = None
    reviews_that_saw: frozenset[str] = frozenset()


def collection_state(collection: ReviewCollection | None) -> str | None:
    if collection is None:
        return None
    if collection.collected:
        return "collected"
    return "failed" if collection.failed else "waiting"


@dataclass(frozen=True, slots=True)
class EscapeStatus:
    """Whether a finding is an escape, and why it is not (or cannot be told yet)."""

    kind: str
    reason: str

    @property
    def is_escape(self) -> bool:
        return self.kind == ESCAPE


def escape_status(finding: Finding, facts: EscapeFacts) -> EscapeStatus:
    """Whether ``finding`` is an escape of the task it names (section 5).

    An escape: some recorded merge of ``introduced_by`` is earlier than the
    report, and the finding was not collected from that task's own review
    (as a finding of its own, or as a sighting on one). While that task's
    collecting is waiting or failed, Foreman cannot tell whether its review
    already knew of the finding, and says so instead of counting it.
    """

    task = finding.introduced_by
    if not task:
        return EscapeStatus(NOT_ESCAPE, "no task is named as having let it in")
    if not facts.merges:
        return EscapeStatus(
            NOT_ESCAPE,
            f"{task} has no recorded merge, so the defect had not reached the default branch "
            "through it",
        )
    reported = parse_time(finding.created_at)
    merged = [value for value in (parse_time(text) for text in facts.merges) if value is not None]
    if reported is None or not merged:
        return EscapeStatus(
            CANNOT_TELL, f"the time of the report or of {task}'s merge cannot be read"
        )
    if not any(value < reported for value in merged):
        return EscapeStatus(
            NOT_ESCAPE,
            f"it was reported ({finding.created_at}) before any merge of {task} "
            f"(the first was at {min(merged).isoformat()}), so the merge did not let it through",
        )
    if (finding.source == "review" and finding.found_task_key == task) or task in facts.reviews_that_saw:
        return EscapeStatus(
            NOT_ESCAPE, f"it came from {task}'s own review, so a check did catch it"
        )
    if facts.collection in ("waiting", "failed"):
        word = "is still waiting to be collected" if facts.collection == "waiting" else "could not be collected"
        return EscapeStatus(
            CANNOT_TELL,
            f"{task}'s review findings {word}, so Foreman cannot tell whether its review "
            "already knew of this finding; it is not counted as an escape yet",
        )
    return EscapeStatus(ESCAPE, f"{task} merged before this was reported")


@dataclass(frozen=True, slots=True)
class EscapeProgress:
    """Where an escape stands: closed, or open and what it waits for."""

    closed: bool
    waits_for: tuple[str, ...]


def check_recorded(finding: Finding) -> bool:
    return finding.check_kind in CHECK_KINDS


def escape_progress(finding: Finding, state: str) -> EscapeProgress:
    """An escape is closed only when its state is fixed or closed by hand and its check is recorded.

    Until then it is open, and ``waits_for`` names what it still needs: the
    fix, the check, or both. ``state`` is the finding's worked-out state, so
    a fix task that is cancelled makes it wait for the fix again.
    """

    waits: list[str] = []
    if state not in (FIXED, CLOSED_BY_HAND):
        waits.append(WAITS_FOR_FIX)
    if not check_recorded(finding):
        waits.append(WAITS_FOR_CHECK)
    return EscapeProgress(closed=not waits, waits_for=tuple(waits))


def counts_as_escape(finding: Finding, state: str) -> bool:
    """Declined findings and duplicates are never counted."""

    return finding.decision not in _NOT_COUNTED_DECISIONS and state != DECLINED


def escape_criterion(finding: Finding) -> str | None:
    """The criterion an escape's missing check adds to the task it is accepted into, or None."""

    check = one_line(finding.missing_check)
    if not check:
        return None
    return f"- {finding.finding_key}: add the check that would have caught it: {check}"


@dataclass(frozen=True, slots=True)
class EscapeRow:
    """One finding that names an introducing task, with everything worked out for it."""

    finding: Finding
    state: str
    status: EscapeStatus
    progress: EscapeProgress


def log_order(rows: Iterable[EscapeRow]) -> list[EscapeRow]:
    """Open escapes first, then closed ones; newest first inside each."""

    newest_first = sorted(rows, key=lambda row: row.finding.created_at, reverse=True)
    return sorted(newest_first, key=lambda row: row.progress.closed)


def escape_numbers(rows: Sequence[EscapeRow], *, merged_tasks: int) -> dict[str, object]:
    """The numbers of section 5, over escapes that count.

    Declined findings and duplicates are left out. ``undetermined`` counts
    those that cannot be told yet (their task's review collecting waits or
    failed); they are not in ``total``.
    """

    counted = [row for row in rows if counts_as_escape(row.finding, row.state)]
    escapes = [row for row in counted if row.status.is_escape]
    by_missed = {name: 0 for name in MISSED_BY}
    unnamed = 0
    built: dict[str, int] = defaultdict(int)
    reviewed: dict[str, int] = defaultdict(int)
    for row in escapes:
        if row.finding.missed_by in by_missed:
            by_missed[row.finding.missed_by] += 1
        else:
            unnamed += 1
        built[row.finding.introduced_built_by or "unknown"] += 1
        reviewed[row.finding.introduced_reviewed_by or "unknown"] += 1
    closed = sum(1 for row in escapes if row.progress.closed)
    tasks_with_escape = len({row.finding.introduced_by for row in escapes})
    return {
        "total": len(escapes),
        "open": len(escapes) - closed,
        "closed": closed,
        "undetermined": sum(1 for row in counted if row.status.kind == CANNOT_TELL),
        "by_missed_by": by_missed,
        "missed_by_not_named": unnamed,
        "by_built_role": dict(sorted(built.items())),
        "by_reviewed_role": dict(sorted(reviewed.items())),
        "merged_tasks": merged_tasks,
        "share_of_merged_tasks": (
            min(1.0, round(tasks_with_escape / merged_tasks, 4))
            if merged_tasks
            else None
        ),
        "escapes_per_merged_task": round(len(escapes) / merged_tasks, 4) if merged_tasks else None,
        "tasks_with_an_escape": tasks_with_escape,
    }


def task_roles(runs: Sequence[Run]) -> tuple[str | None, str | None]:
    """``(built by, reviewed by)``: the roles of a task's developer report and of its last verdict.

    The role that did the work is the one whose last completed run returned a
    ``developer_report``; the one that reviewed it, the one whose last
    completed run returned a ``review_verdict``. ``None`` where the task has
    no such run.
    """

    built: str | None = None
    reviewed: str | None = None
    for run in runs:
        record = run.record if isinstance(run.record, dict) else None
        if record is None or run.status != "completed":
            continue
        if record.get("kind") == "developer_report":
            built = run.role_id
        elif record.get("kind") == "review_verdict":
            reviewed = run.role_id
    return built, reviewed
