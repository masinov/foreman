"""Which steps of a project's workflow are human gates, and what kind a task's block is.

A ``blocked`` task's block is on record (``domain/blocks.py``): its kind, its
step and what carrying on needs, written by whoever blocked it. A person is
shown three kinds, a mapping of the record: ``gate`` (waiting at a human gate
for a decision), ``question`` (waiting for an answer) and ``engine`` (every
other block). The human-gate steps of a project's workflow (the steps whose
role is ``_builtin:human_gate``) are still answered here, once, for their
policies and what each gate decides on (ADR-0024).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from ..domain.blocks import RESUMING_KINDS, SHOWN_KINDS, Block, write_scope_of
from ..domain.models import Project, Task
from ..domain.workflow_instances import WorkflowInstance
from ..store import ForemanStore
from .roles import RoleDefinition
from .task_workflow import task_workflow
from .workflows import WorkflowDefinition

#: The workflow role that marks a step as a human decision point.
HUMAN_GATE_ROLE = "_builtin:human_gate"

#: The reason ``_builtin:human_gate`` writes when it parks a task. Used only as
#: a tie-breaker when the workflow definition cannot answer.
HUMAN_GATE_BLOCKED_REASON = "Awaiting human approval"

#: The kinds of block a person is shown, a mapping of the block's record.
#: ``gate`` is waiting for a person and is resolved with ``foreman
#: approve``/``deny``; ``engine`` is every other block (a limit, an unhandled
#: outcome, a branch violation, an engine error, a person's Block) and is
#: resolved with ``foreman task unblock`` or by editing the task.
#: ``question`` is an agent's question to a person (ADR-0041 section 4): the
#: task waits for an answer, resolved with ``foreman task answer``.
BLOCKED_KINDS: tuple[str, ...] = SHOWN_KINDS


# ── The human-gate steps of a workflow ────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class WorkflowGateSteps:
    """Which steps of one workflow are human gates.

    ``step_ids`` is ``None`` when the workflow could not be loaded at all (a
    missing or broken TOML file, or a project pointing at a workflow that no
    longer exists). Keeping that distinct from "loaded, and has no gate steps"
    is what lets the classification of a block made before blocks were
    recorded fall back to the gate builtin's own blocked reason
    (``history/legacy_blocks.py``).
    """

    step_ids: frozenset[str] | None
    gate_step_ids: frozenset[str] = frozenset()
    #: Each gate step's policy name (``plan_approval``, ``merge_approval``), or
    #: ``None`` for a gate that always waits for a person.
    gate_policies: Mapping[str, str | None] = field(default_factory=dict)
    #: The steps each gate is reached from: the step whose work it decides on
    #: (a plan approval is of the plan the step before it wrote).
    gate_sources: Mapping[str, frozenset[str]] = field(default_factory=dict)

#: Used when no workflow could be resolved for a project.
UNKNOWN_WORKFLOW = WorkflowGateSteps(step_ids=None)


def resolve_gate_steps(
    store: ForemanStore,
    task: Task | None,
    *,
    roles: Mapping[str, RoleDefinition] | None = None,
    workflows: Mapping[str, WorkflowDefinition] | None = None,
    open_instances: Mapping[str, WorkflowInstance] | None = None,
    project: Project | None = None,
) -> WorkflowGateSteps:
    """Return the human-gate steps of a task's workflow, tolerating load failures.

    The task's workflow is the one it started with (ADR-0053 decision 1,
    ``definitions/task_workflow.py``). ``roles``, ``workflows`` and
    ``open_instances`` are the project's, and ``project`` the task's, when the
    caller has them loaded (a listing of many tasks). A workflow that will not load must not take a dashboard or a
    board listing down with it, so every failure resolves to
    :data:`UNKNOWN_WORKFLOW`.
    """

    if task is None:
        return UNKNOWN_WORKFLOW
    try:
        workflow = task_workflow(
            store,
            task,
            roles=roles,
            workflows=workflows,
            open_instances=open_instances,
            project=project,
        )
    except Exception:  # noqa: BLE001 - a broken definition must not hide tasks
        return UNKNOWN_WORKFLOW
    if workflow is None:
        return UNKNOWN_WORKFLOW
    return workflow_gate_steps(workflow)


def workflow_gate_steps(workflow: WorkflowDefinition) -> WorkflowGateSteps:
    """The human-gate steps of a workflow already loaded."""

    return WorkflowGateSteps(
        step_ids=frozenset(step.id for step in workflow.steps),
        gate_step_ids=frozenset(
            step.id for step in workflow.steps if step.role == HUMAN_GATE_ROLE
        ),
        gate_policies={
            step.id: step.policy
            for step in workflow.steps
            if step.role == HUMAN_GATE_ROLE
        },
        gate_sources={
            step.id: steps_into(workflow, step.id)
            for step in workflow.steps
            if step.role == HUMAN_GATE_ROLE
        },
    )


def steps_into(workflow: WorkflowDefinition, step_id: str) -> frozenset[str]:
    """The steps a workflow reaches ``step_id`` from (itself left out)."""

    return frozenset(
        transition.from_step
        for transition in workflow.transitions
        if transition.to_step == step_id and transition.from_step != step_id
    )


def block_of(store: ForemanStore | None, task: Task) -> Block | None:
    """A blocked task's block record (``domain/blocks.py``), or None when it is not blocked.

    A task blocked before blocks were recorded (or by an engine of the
    version before) has none: it is given one here, once, by the rules of
    that time (``history/legacy_blocks.py``), and the record is written so
    that it is read from then on. ``task`` carries it after the call.
    """

    if task.status != "blocked":
        return None
    if task.block is not None:
        return task.block
    if store is None:
        return None
    from ..history.legacy_blocks import classify_unrecorded_block

    block = classify_unrecorded_block(store, task)
    if not store.record_task_block(task.id, block):
        # Written meanwhile: the stored record stands.
        fresh = store.get_task(task.id)
        if fresh is not None and fresh.status == "blocked" and fresh.block is not None:
            block = fresh.block
    task.block = block
    return block


def blocked_kind(task: Task, store: ForemanStore | None) -> str | None:
    """``gate``, ``question`` or ``engine`` for a blocked task, or None when it is not blocked.

    A mapping of the task's block record: a gate and a question are shown as
    themselves, every other kind as the engine's (``BLOCKED_KINDS``).
    """

    block = block_of(store, task)
    if block is None:
        return None if task.status != "blocked" else "engine"
    return block.shown_kind


def blocked_kind_counts(tasks: Iterable[Task], store: ForemanStore | None) -> dict[str, int]:
    """Count blocked tasks by kind. Keys are always present, even at zero."""

    counts = {kind: 0 for kind in BLOCKED_KINDS}
    for task in tasks:
        kind = blocked_kind(task, store)
        if kind is not None:
            counts[kind] += 1
    return counts


def engine_block(
    workflow: WorkflowDefinition | None,
    kind: str,
    *,
    step: str | None,
    parked_at: str | None,
    route: Mapping[str, object] | None = None,
    write_scope: Mapping[str, object] | None = None,
) -> Block:
    """The record of a block the engine makes, the task left at ``parked_at``.

    A block that leaves the task at one of the workflow's human gates (a
    merge whose branch moved, a gate's own cap, a route after a decision
    that could not be read, an engine error at the gate) is that gate's: a
    person decides it there, as they always have. A project limit or no
    model left is the engine's wherever the task stands: the gate never
    ran, and Unblock carries on at it.
    """

    if (
        parked_at
        and workflow is not None
        and kind not in ("project_limit", "models_exhausted")
        and (gate := workflow.get_step(parked_at)) is not None
        and gate.role == HUMAN_GATE_ROLE
    ):
        return Block(kind="gate", step=parked_at, resume_at=parked_at)
    resume_at = parked_at if kind in RESUMING_KINDS else None
    return Block(
        kind=kind,
        step=step,
        resume_at=resume_at,
        route=route,
        write_scope=write_scope_of(write_scope) if write_scope is not None else None,
    )


def step_cap(store: ForemanStore, task: Task, step_id: str) -> int | None:
    """A step's ``max_visits`` in the task's workflow, or None."""

    workflow = task_workflow(store, task)
    step = workflow.get_step(step_id) if workflow is not None else None
    return step.max_visits if step is not None else None


#: The event a task's block carries when git failed while its route was chosen.
ROUTE_UNREADABLE_EVENT = "workflow.route_unreadable"


#: The event a task's block carries when the time limit stopped a step that
#: changed nothing on the branch (a review).
STEP_TIMED_OUT_EVENT = "workflow.step_timed_out"

#: The event a task's block carries when a step ended for a reason that was
#: not its work: its worker was lost and the retries ran out, or the tests
#: could not be run at all. The steps before it stand.
STEP_LOST_EVENT = "workflow.step_lost"
