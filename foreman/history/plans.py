"""Whether a planner's plan was applied to a task (ADR-0041 section 5).

The fact ``planned`` is read here, below the engine, so that every place that
chooses a route (the engine, a gate decision, a proposal's card) reads the
same events and gets the same answer.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..domain.models import Event

#: The kind of record the planner role declares.
PLAN_KIND = "plan"

#: The event a finished plan is recorded with, once it was applied to the task.
PLAN_EVENT = "engine.plan_recorded"

#: The event of a plan sent back to its planner, not applied: a check of it did not fail before the work.
PLAN_SENT_BACK_EVENT = "engine.plan_sent_back"


def applied_plan_run_ids(events: Sequence[Event]) -> set[str]:
    """The runs whose plan was applied to the task: a refused plan has no such event."""

    return {
        str(event.payload["plan_run_id"])
        for event in events
        if event.event_type == PLAN_EVENT and event.payload.get("plan_run_id")
    }
