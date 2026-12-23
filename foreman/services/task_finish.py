"""How a done task finished, and who did what a person did on a task's runs.

The task page, the sprint's list and board say how a done task left its
workflow: merged by Foreman, merged by a person by hand
(``docs/adr/new-a-hand-merge-is-the-tasks-merge.md``), ended through a
workflow without a merge step (ADR-0053 decision 4: nothing merged, its
branch kept), or closed by a person without a merge Foreman knows of. Only
what happened since the task was last reopened counts.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..domain.hand_merge import (
    ENDED_WITHOUT_MERGE_EVENT,
    MERGE_CORRECTED_EVENT,
    MERGE_ROLE,
    PERSON_BACKEND,
    hand_merged_by,
    is_hand_merge_payload,
    merge_recorded_at,
    not_before,
)
from ..definitions.workflows import text_has_merge_step
from ..domain.models import Event, Run, Task
from ..history.merges import correction_since_reopen, merged_by_hand, merges_since_reopen, reopened_at
from ..store import ForemanStore

CLOSED_EVENT = "human.task_completed"
GATE_ROLE = "_builtin:human_gate"

#: How a done task finished.
MERGED = "merged"
MERGED_BY_HAND = "merged_by_hand"
CLOSED_BY_HAND = "closed_by_hand"
ENDED_WITHOUT_MERGE = "ended_without_merge"
#: Ended past a merge a person passed over (``foreman task move``): not merged.
MERGE_PASSED_OVER = "merge_passed_over"


def _since(event: Event | None, reopened: str | None) -> Event | None:
    if event is None:
        return None
    return event if reopened is None or not_before(event.timestamp, reopened) else None


def task_finish(store: ForemanStore, task: Task) -> dict[str, Any] | None:
    """How a done task finished: ``{how, by, at, sha, reason}``, or None for any other task.

    ``how`` is ``merged`` (Foreman's merge step; ``by`` is None),
    ``merged_by_hand`` (``by`` is the person who merged) or
    ``closed_by_hand`` (``by`` is the person who closed it; no merge since
    it was reopened) or ``ended_without_merge`` (its workflow has no merge
    step: nothing was merged, and ``sha`` is its branch's commit as it
    ended, kept as what it produced; ``by`` is None) or ``merge_passed_over``
    (a person moved it past its merge, ``foreman task move``, and its
    workflow ended without one: ``by`` is that person, ``reason`` the
    move's, ``sha`` its branch's commit as it ended). ``reason`` is the
    person's, when one closed it. A merge whose recorded commit a person
    corrected (``foreman task correct-merge``) has the corrected ``sha`` and
    ``at``, and ``corrected``: ``{by, at, reason, earlier_sha}``.
    """

    if task.status != "done":
        return None
    reopened = reopened_at(store, task)
    merged = store.last_recorded_merge(task.id)
    if merged is not None and reopened is not None:
        # By when it was recorded: a hand merge's own time is its commit's.
        merged = merged if not_before(merge_recorded_at(merged), reopened) else None
    closed = _since(store.latest_task_event(task.id, CLOSED_EVENT), reopened)
    reason = closed.payload.get("reason") if closed is not None else None
    correction = _since(store.latest_task_event(task.id, MERGE_CORRECTED_EVENT), reopened)
    if merged is not None or correction is not None:
        # Retention may have pruned the merge's event and left its
        # correction, whose earlier record says who merged by hand.
        payload = merged.payload if merged is not None else correction.payload.get("earlier") or {}
        by_hand = is_hand_merge_payload(payload)
        finish = {
            "how": MERGED_BY_HAND if by_hand else MERGED,
            "by": payload.get("by") if by_hand else None,
            "at": merged.timestamp if merged is not None else None,
            "sha": payload.get("sha"),
            "reason": reason or (payload.get("reason") if by_hand else None),
        }
        if correction is not None:
            finish["at"] = correction.payload.get("merged_at") or finish["at"]
            finish["sha"] = correction.payload.get("sha")
            finish["corrected"] = {
                "by": correction.payload.get("by"),
                "at": correction.timestamp,
                "reason": correction.payload.get("reason"),
                "earlier_sha": (correction.payload.get("earlier") or {}).get("sha"),
            }
        return finish
    kept = merges_since_reopen(store, task)
    if kept:
        # Retention has pruned the merge's events: its kept record says it.
        by_hand = merged_by_hand(store, task)
        finish = {
            "how": MERGED_BY_HAND if by_hand else MERGED,
            "by": by_hand.get("by"),
            "at": kept[-1].merged_at,
            "sha": kept[-1].sha,
            "reason": reason,
        }
        corrected = correction_since_reopen(store, task)
        if corrected is not None:
            value = corrected.value or {}
            finish["corrected"] = {
                "by": corrected.actor,
                "at": corrected.at,
                "reason": value.get("reason"),
                "earlier_sha": (value.get("earlier") or {}).get("sha"),
            }
        return finish
    ended = _since(store.latest_task_event(task.id, ENDED_WITHOUT_MERGE_EVENT), reopened)
    passed_over = ended.payload.get("merge_passed_over") if ended is not None else None
    if isinstance(passed_over, dict):
        move = (
            store.get_transition(str(passed_over["transition_id"]))
            if passed_over.get("transition_id")
            else None
        )
        return {
            "how": MERGE_PASSED_OVER,
            "by": passed_over.get("by"),
            "at": ended.timestamp,
            "sha": ended.payload.get("head_sha"),
            "reason": move.reason if move is not None else None,
        }
    if ended is not None:
        return {
            "how": ENDED_WITHOUT_MERGE,
            "by": None,
            "at": ended.timestamp,
            "sha": ended.payload.get("head_sha"),
            "reason": None,
        }
    if closed is not None:
        return {
            "how": CLOSED_BY_HAND,
            "by": closed.payload.get("by"),
            "at": closed.timestamp,
            "sha": None,
            "reason": reason,
        }
    if merged is None and reopened is None:
        # The events of a task done long ago may have been pruned; its
        # workflow instance is kept for good, and one without a merge step
        # still says the task ended without a merge.
        instance = store.workflow_instance("task", task.id)
        if instance is not None and not text_has_merge_step(instance.definition_text):
            return {
                "how": ENDED_WITHOUT_MERGE,
                "by": None,
                "at": instance.ended_at or task.completed_at,
                "sha": None,
                "reason": None,
            }
    return None


def run_actors(store: ForemanStore, runs: Iterable[Run]) -> dict[str, str]:
    """Who did each run a person did, by run id: the gate's decider, the hand merge's merger.

    A decision recorded before people were named says only ``human``; the
    page calls that "a user".
    """

    runs = list(runs)
    gates = [run.id for run in runs if run.role_id == GATE_ROLE and run.agent_backend == PERSON_BACKEND]
    actors = {run_id: decision.decided_by for run_id, decision in store.human_gate_decisions_by_run(gates).items()}
    for run in runs:
        if run.role_id == MERGE_ROLE and run.agent_backend == PERSON_BACKEND:
            who = hand_merged_by(run.record)
            if who:
                actors[run.id] = who
    return actors
