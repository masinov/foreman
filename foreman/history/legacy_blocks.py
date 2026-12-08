"""The record of a block made before blocks were recorded, by the rules of that time.

A task blocked before migration 64, or by an engine of the version before it
still running on the migrated database, has no block record. On its first read
it is given one, once (``definitions/gate_steps.block_of`` writes it), by the
rules every reader used until then: the reason's words, the task's step looked
up in the project's workflow, and the block's events. After that its record is
read, as every other block's is.

This is the one module that still reads a reason's words or a task's events
to learn what kind a block is (``tests/test_block_record.py`` guards it), and
only for a task with no record.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from ..definitions.gate_steps import (
    HUMAN_GATE_BLOCKED_REASON,
    ROUTE_UNREADABLE_EVENT,
    STEP_LOST_EVENT,
    STEP_TIMED_OUT_EVENT,
    resolve_gate_steps,
)
from ..definitions.layers import project_definitions
from ..definitions.question import QUESTION_BLOCKED_REASON
from ..domain.blocks import Block, resuming, write_scope_of
from ..domain.models import Project, Task
from ..store import ForemanStore
from .step_start import UNCHECKED_WORDS, VIOLATION_EVENT

#: What the record says it was classified from.
CLASSIFIED_FROM = "the rules before blocks were recorded"

#: The events a project limit blocked a task with, and the one for no model left.
_PROJECT_LIMIT_EVENTS = ("workflow.loop_limit", "gate.cost_exceeded", "gate.time_exceeded")
_MODELS_EXHAUSTED_EVENT = "workflow.models_exhausted"


def classify_unrecorded_block(store: ForemanStore, task: Task) -> Block:
    """The record a blocked task without one is given, by the rules of the time."""

    block = _classify(store, task)
    unchecked = UNCHECKED_WORDS in (task.blocked_reason or "")
    scope = _write_scope_block(store, task)
    if unchecked or scope is not None:
        block = block.with_account(unchecked=unchecked, violation=scope)
    return replace(block, classified_from=CLASSIFIED_FROM)


def _classify(store: ForemanStore, task: Task) -> Block:
    reason = task.blocked_reason or ""
    step = task.workflow_current_step
    if reason == QUESTION_BLOCKED_REASON:
        return Block(kind="question", step=step, resume_at=step)
    project = store.get_project(task.project_id)
    gates = resolve_gate_steps(store, project)
    limit = _limit_block(store, task)
    if step and gates.step_ids is not None and step in gates.step_ids:
        if step in gates.gate_step_ids and limit is None:
            return Block(kind="gate", step=step, resume_at=step)
    elif reason == HUMAN_GATE_BLOCKED_REASON:
        return Block(kind="gate", step=step, resume_at=step)
    unreadable = _unreadable_route_block(store, task)
    if unreadable is not None:
        return Block(
            kind="route_unreadable",
            step=step,
            route={"trigger": str(unreadable.get("trigger")), "carried_output": unreadable.get("carried_output")},
        )
    if _capped_step_block(store, project, task) is not None:
        return resuming("step_cap", step)
    timed_out = _timed_out_step_block(store, task)
    if timed_out is not None:
        return resuming(timed_out, step)
    if limit is not None:
        return resuming(limit, step)
    if _write_scope_block(store, task) is not None:
        return Block(kind="write_scope", step=step)
    return Block(kind="unrecorded", step=step)


def _capped_step_block(store: ForemanStore, project: Project | None, task: Task) -> str | None:
    """The step whose own cap blocks the task: its latest cap event names it and the reason."""

    step_id = task.workflow_current_step
    if not step_id or project is None or not project.workflow_id:
        return None
    try:
        workflow = project_definitions(store, project.id).workflows.get(project.workflow_id)
    except Exception:  # noqa: BLE001 - a broken definition must not break reading
        return None
    step = workflow.get_step(step_id) if workflow is not None else None
    if step is None or step.max_visits is None:
        return None
    caps = [event for event in store.list_events(task_id=task.id) if event.event_type == "workflow.step_cap"]
    if not caps:
        return None
    latest = caps[-1].payload
    reason = str(latest.get("reason") or "")
    if latest.get("step") != step_id or not reason or not (task.blocked_reason or "").startswith(reason):
        return None
    return step_id


def _unreadable_route_block(store: ForemanStore, task: Task) -> Mapping[str, object] | None:
    """What the latest ``route_unreadable`` event recorded, when it is this block's."""

    if not task.workflow_current_step:
        return None
    events = [e for e in store.list_events(task_id=task.id) if e.event_type == ROUTE_UNREADABLE_EVENT]
    if not events:
        return None
    latest = events[-1].payload
    reason = str(latest.get("reason") or "")
    if (
        latest.get("step") != task.workflow_current_step
        or not reason
        or not (task.blocked_reason or "").startswith(reason)
    ):
        return None
    return latest


def _limit_block(store: ForemanStore, task: Task) -> str | None:
    """``project_limit`` or ``models_exhausted`` when the latest run recorded such a block."""

    if not task.workflow_current_step:
        return None
    latest = store.get_latest_run(task.id)
    if latest is None:
        return None
    for kind in (*_PROJECT_LIMIT_EVENTS, _MODELS_EXHAUSTED_EVENT):
        event = store.latest_task_event(task.id, kind)
        if event is not None and event.run_id == latest.id:
            return "models_exhausted" if kind == _MODELS_EXHAUSTED_EVENT else "project_limit"
    return None


def _timed_out_step_block(store: ForemanStore, task: Task) -> str | None:
    """``step_timed_out`` or ``step_lost`` when the latest such event is this block's."""

    if not task.workflow_current_step:
        return None
    kinds = (STEP_TIMED_OUT_EVENT, STEP_LOST_EVENT)
    events = [e for e in store.list_events(task_id=task.id) if e.event_type in kinds]
    if not events:
        return None
    latest = events[-1]
    reason = str(latest.payload.get("reason") or "")
    if (
        latest.payload.get("step") != task.workflow_current_step
        or not reason
        or not (task.blocked_reason or "").startswith(reason)
    ):
        return None
    return "step_timed_out" if latest.event_type == STEP_TIMED_OUT_EVENT else "step_lost"


def _write_scope_block(store: ForemanStore, task: Task) -> dict[str, object] | None:
    """The write-scope violation in the block's reason, when no Unblock came after it."""

    if not task.blocked_reason:
        return None
    event = store.latest_task_event(task.id, VIOLATION_EVENT)
    if event is None:
        return None
    detail = str(event.payload.get("detail") or "")
    if not detail or detail not in task.blocked_reason:
        return None
    later = store.latest_task_event(task.id, "human.task_unblocked")
    if later is not None and (later.timestamp, later.id) > (event.timestamp, event.id):
        return None
    return write_scope_of(event.payload)


__all__ = ["CLASSIFIED_FROM", "classify_unrecorded_block"]
