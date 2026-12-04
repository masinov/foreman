"""How a done task finished, and who did what a person did on a task's runs.

The task page, the sprint's list and board say how a done task left its
workflow: merged by Foreman, merged by a person by hand
(``docs/adr/new-a-hand-merge-is-the-tasks-merge.md``), or closed by a person
without a merge Foreman knows of. Only what happened since the task was last
reopened counts.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..domain.hand_merge import (
    MERGE_EVENT,
    MERGE_ROLE,
    PERSON_BACKEND,
    hand_merged_by,
    is_hand_merge_payload,
    not_before,
)
from ..domain.models import Event, Run, Task
from ..store import ForemanStore

CLOSED_EVENT = "human.task_completed"
REOPENED_EVENT = "human.task_reopened"
GATE_ROLE = "_builtin:human_gate"

#: How a done task finished.
MERGED = "merged"
MERGED_BY_HAND = "merged_by_hand"
CLOSED_BY_HAND = "closed_by_hand"


def _since(event: Event | None, reopened: Event | None) -> Event | None:
    if event is None:
        return None
    return event if reopened is None or not_before(event.timestamp, reopened.timestamp) else None


def task_finish(store: ForemanStore, task: Task) -> dict[str, Any] | None:
    """How a done task finished: ``{how, by, at, sha, reason}``, or None for any other task.

    ``how`` is ``merged`` (Foreman's merge step; ``by`` is None),
    ``merged_by_hand`` (``by`` is the person who merged) or
    ``closed_by_hand`` (``by`` is the person who closed it; no merge since
    it was reopened). ``reason`` is the person's, when one closed it.
    """

    if task.status != "done":
        return None
    reopened = store.latest_task_event(task.id, REOPENED_EVENT)
    merged = _since(store.latest_task_event(task.id, MERGE_EVENT), reopened)
    closed = _since(store.latest_task_event(task.id, CLOSED_EVENT), reopened)
    reason = closed.payload.get("reason") if closed is not None else None
    if merged is not None:
        by_hand = is_hand_merge_payload(merged.payload)
        return {
            "how": MERGED_BY_HAND if by_hand else MERGED,
            "by": merged.payload.get("by") if by_hand else None,
            "at": merged.timestamp,
            "sha": merged.payload.get("sha"),
            "reason": reason or (merged.payload.get("reason") if by_hand else None),
        }
    if closed is not None:
        return {
            "how": CLOSED_BY_HAND,
            "by": closed.payload.get("by"),
            "at": closed.timestamp,
            "sha": None,
            "reason": reason,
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
