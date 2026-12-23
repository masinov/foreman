"""A task's merges since it was last reopened, read from what retention keeps.

A merge a person records is stamped with its commit's time, so its
``engine.merge`` event can be pruned long before the reopening it was recorded
after (FOR-F343). What is asked here is read from ``task_merges``
(``recorded_at``), the ledger of moves and the ledger of facts, which are kept
for good; an event is read only for what was recorded before those were.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..domain.facts import PERSON_SAID, Fact
from ..domain.findings import TaskMerge, parse_time
from ..domain.hand_merge import REOPENED_EVENT, is_hand_merge_payload, merge_recorded_at, not_before

if TYPE_CHECKING:  # pragma: no cover
    from ..domain.models import Task
    from ..store import ForemanStore

_OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def reopened_at(store: "ForemanStore", task: "Task") -> str | None:
    """When the task was last reopened, or None: what is older is of its earlier life."""

    return store.last_person_move_at(task.id, "reopen", REOPENED_EVENT)


def merges_since_reopen(store: "ForemanStore", task: "Task") -> list[TaskMerge]:
    """The merges that stand for the task and were recorded since it was last reopened, in that order.

    By when each was recorded, not by its commit's time: a person may
    record, after a reopening, a merge they made before it.
    """

    if not task.task_key:
        return []
    merges = store.task_merges(task.project_id, task.task_key)
    if not merges:
        return []
    reopened = reopened_at(store, task)
    return sorted(
        (merge for merge in merges if reopened is None or not_before(merge.recorded_at, reopened)),
        key=lambda merge: parse_time(merge.recorded_at) or _OLDEST,
    )


def correction_since_reopen(store: "ForemanStore", task: "Task") -> Fact | None:
    """The last correction of the task's merge since it was reopened (its ``merge.corrected`` fact), or None."""

    reopened = reopened_at(store, task)
    return next(
        (
            fact
            for fact in reversed(store.facts(task.id))
            if fact.name == "merge.corrected" and (reopened is None or not_before(fact.at, reopened))
        ),
        None,
    )


def merged_by_hand(store: "ForemanStore", task: "Task") -> dict[str, Any]:
    """Who made by hand the merge the task has since it was reopened: ``{by_hand, by}``, or empty for Foreman's.

    For a task with such a merge (``merges_since_reopen``). A correction
    changes the commit, not who merged: it names who did in ``earlier``.
    """

    reopened = reopened_at(store, task)
    event = store.last_recorded_merge(task.id)
    if event is not None and (reopened is None or not_before(merge_recorded_at(event), reopened)):
        return _by_hand(event.payload)
    corrected = correction_since_reopen(store, task)
    if corrected is not None:
        return _by_hand((corrected.value or {}).get("earlier"))
    landed = next((fact for fact in reversed(store.facts(task.id)) if fact.name == "merge.landed"), None)
    if landed is None or landed.level != PERSON_SAID:
        return {}
    return {"by_hand": True, "by": landed.actor}


def _by_hand(recorded: Mapping[str, Any] | None) -> dict[str, Any]:
    if not is_hand_merge_payload(recorded):
        return {}
    return {"by_hand": True, "by": (recorded or {}).get("by")}


__all__ = ["correction_since_reopen", "merged_by_hand", "merges_since_reopen", "reopened_at"]
