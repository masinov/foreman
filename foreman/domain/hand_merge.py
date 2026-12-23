"""A task's merge made by a person, as Foreman records it (`docs/adr/new-a-hand-merge-is-the-tasks-merge.md`).

A merge a person made outside the engine is recorded the way the engine
records its own: a run of the workflow's merge step and an ``engine.merge``
event on it, so that every reader of a task's merges (``task_merges`` and the
review collecting, written by the event's triggers; the outcome numbers; the
findings a merge fixes; the sprint's counts) counts it. What tells it apart is
who acted: the run's backend is a person's (``human``), its record is a
``hand_merge`` naming the person, and the event carries ``by`` and
``by_hand``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .findings import parse_time
from .models import Event

#: The event that records a task's merge, whoever made it.
MERGE_EVENT = "engine.merge"
#: The event that records a person's correction of which commit is a task's
#: merge (``docs/adr/ADR-0060-a-merge-record-is-corrected-by-its-own-act.md``).
MERGE_CORRECTED_EVENT = "human.merge_corrected"
#: The event that records a task ended through a workflow without a merge
#: step (ADR-0053 decision 4): done, nothing merged, its branch kept.
ENDED_WITHOUT_MERGE_EVENT = "engine.task_ended_without_merge"
#: The event that records a person reopened a task: a merge recorded before it
#: is of the task's earlier life.
REOPENED_EVENT = "human.task_reopened"
#: The role of the workflow's merge step.
MERGE_ROLE = "_builtin:merge"
#: The backend of a run a person did.
PERSON_BACKEND = "human"
#: The record kind of a merge run a person made.
HAND_MERGE_KIND = "hand_merge"
#: The step a hand merge is recorded at when the workflow names no merge step.
DEFAULT_MERGE_STEP = "merge"


def is_hand_merge_payload(payload: Mapping[str, Any] | None) -> bool:
    """Whether an ``engine.merge`` event's facts say a person made the merge."""

    return bool(payload) and payload.get("by_hand") is True


def merge_recorded_at(event: Event) -> str:
    """When a merge's event was recorded: what "since the task was reopened" asks.

    A hand merge's event is stamped with its commit's time, which may be
    before the reopening it was recorded after; ``recorded_at`` says when a
    person recorded it. Any other event is stamped when it is recorded.
    """

    return str((event.payload or {}).get("recorded_at") or event.timestamp)


def hand_merge_record(
    *,
    merged_by: str,
    merged_via: str,
    sha: str,
    target: str,
    branch_head: str | None,
    reason: str,
    recorded_at: str,
) -> dict[str, Any]:
    """The record a hand merge's run keeps: who merged, through what, which commit, and why."""

    return {
        "kind": HAND_MERGE_KIND,
        "fields": {
            "merged_by": merged_by,
            "merged_via": merged_via,
            "sha": sha,
            "target": target,
            "branch_head": branch_head,
            "reason": reason,
            "recorded_at": recorded_at,
        },
    }


def hand_merged_by(record: Mapping[str, Any] | None) -> str | None:
    """The person a run's record says merged by hand, or None for any other run."""

    if not record or record.get("kind") != HAND_MERGE_KIND:
        return None
    fields = record.get("fields")
    if not isinstance(fields, Mapping):
        return None
    who = str(fields.get("merged_by") or "").strip()
    return who or None


def not_before(later: str | None, earlier: str | None) -> bool:
    """Whether the stored time ``later`` is at or after ``earlier``, whatever ISO 8601 form each is in.

    A time read back from Postgres has lost the text it was written as
    (``...21Z`` for ``...21.000000Z``), so stored times are compared as instants.
    """

    first, second = parse_time(later), parse_time(earlier)
    if first is None or second is None:
        return (later or "") >= (earlier or "")
    return first >= second
