"""Which steps of a project's workflow are human gates, and why a task is blocked.

A ``blocked`` task is either waiting at a human gate for a person's decision
or was stopped by the engine (its dead-letter state). Telling the two apart
needs the project's workflow: the steps whose role is ``_builtin:human_gate``.
The CLI, the dashboard, the engine and the rules for a person's changes all
ask this, so it is answered once, here, from the project's definitions
(ADR-0024).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from ..domain.models import Project, Task
from ..definitions.question import QUESTION_BLOCKED_REASON
from ..store import ForemanStore
from .layers import project_definitions
from .workflows import WorkflowDefinition

#: The workflow role that marks a step as a human decision point.
HUMAN_GATE_ROLE = "_builtin:human_gate"

#: The reason ``_builtin:human_gate`` writes when it parks a task. Used only as
#: a tie-breaker when the workflow definition cannot answer.
HUMAN_GATE_BLOCKED_REASON = "Awaiting human approval"

#: The two ways a task ends up ``blocked``. ``gate`` is waiting for a person and
#: is resolved with ``foreman approve``/``deny``; ``engine`` is the engine's
#: dead-letter state (loop limit, unhandled outcome, cost or time gate, branch
#: violation, failure isolation, a user's Block) and is resolved with
#: ``foreman task unblock`` or by editing the task.
#: ``question`` is an agent's question to a person (ADR-0041 section 4): the
#: task waits for an answer, resolved with ``foreman task answer``.
BLOCKED_KINDS: tuple[str, ...] = ("gate", "question", "engine")


# ── Dead-letter classification ────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class WorkflowGateSteps:
    """Which steps of one workflow are human gates.

    ``step_ids`` is ``None`` when the workflow could not be loaded at all (a
    missing or broken TOML file, or a project pointing at a workflow that no
    longer exists). Keeping that distinct from "loaded, and has no gate steps"
    is what lets :func:`blocked_kind` fall back to the gate builtin's own
    blocked reason instead of silently calling every gated task an engine
    failure.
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


def resolve_gate_steps(store: ForemanStore, project: Project | None) -> WorkflowGateSteps:
    """Return the human-gate steps of a project's workflow, tolerating load failures.

    The workflow is the project's own when it keeps one under that id
    (ADR-0024). A workflow that will not load must not take a dashboard or a
    board listing down with it, so every failure resolves to
    :data:`UNKNOWN_WORKFLOW`.
    """

    if project is None or not project.workflow_id:
        return UNKNOWN_WORKFLOW

    try:
        workflows = project_definitions(store, project.id).workflows
    except Exception:  # noqa: BLE001 - a broken definition must not hide tasks
        return UNKNOWN_WORKFLOW

    workflow = workflows.get(project.workflow_id)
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


def blocked_kind(
    task: Task, gates: WorkflowGateSteps, store: ForemanStore | None = None
) -> str | None:
    """Classify why a task is blocked, or return None when it is not blocked.

    The task's persisted step decides: a step the project's workflow runs with
    ``_builtin:human_gate`` is a ``gate``, and anything else is the engine's
    dead-letter state. A persisted step alone is not enough — the engine also
    persists a resume point when it blocks a task after a failure — so the step
    has to be looked up in the workflow rather than merely be present.

    A block by a project limit, or for lack of a model, is the engine's wherever
    the task stands, a human gate step included: the gate never ran, and only
    Unblock carries on (it resumes at the gate once the limit allows). Told by
    the block's own run, so it needs the ``store``; without one a task at a gate
    step is a gate.
    """

    if task.status != "blocked":
        return None
    if (task.blocked_reason or "") == QUESTION_BLOCKED_REASON:
        return "question"
    step = task.workflow_current_step
    if step and gates.step_ids is not None and step in gates.step_ids:
        if step not in gates.gate_step_ids:
            return "engine"
        if store is not None and limit_block(store, task):
            return "engine"
        return "gate"
    # No usable step: the gate builtin's own reason is the only signal left.
    return "gate" if (task.blocked_reason or "") == HUMAN_GATE_BLOCKED_REASON else "engine"


def blocked_kind_counts(
    tasks: Iterable[Task], gates: WorkflowGateSteps, store: ForemanStore | None = None
) -> dict[str, int]:
    """Count blocked tasks by kind. Keys are always present, even at zero."""

    counts = {kind: 0 for kind in BLOCKED_KINDS}
    for task in tasks:
        kind = blocked_kind(task, gates, store)
        if kind is not None:
            counts[kind] += 1
    return counts


def capped_step_block(store: ForemanStore, project: Project | None, task: Task) -> str | None:
    """The step whose own cap (``max_visits``) blocks a task, or None.

    Told by the block itself, not by the counts: the task's latest
    ``workflow.step_cap`` event names this step and the reason the task is
    blocked with. A cost or time limit, a step out of models or a person's
    block can also leave a task at a capped step with its count at the cap,
    and those are not a cap's (sprint 69 review).
    """

    step_id = task.workflow_current_step
    if task.status != "blocked" or not step_id or project is None or not project.workflow_id:
        return None
    try:
        workflow = project_definitions(store, project.id).workflows.get(project.workflow_id)
    except Exception:  # noqa: BLE001 - a broken definition must not break unblocking
        return None
    step = workflow.get_step(step_id) if workflow is not None else None
    if step is None or step.max_visits is None:
        return None
    caps = [
        event
        for event in store.list_events(task_id=task.id)
        if event.event_type == "workflow.step_cap"
    ]
    if not caps:
        return None
    latest = caps[-1].payload
    # What the block's own checks found (a cut-off step's range, a git error
    # at an unblock) is added to the cap's reason, never in front of it.
    reason = str(latest.get("reason") or "")
    if latest.get("step") != step_id or not reason or not (task.blocked_reason or "").startswith(reason):
        return None
    return step_id


def step_cap(store: ForemanStore, project: Project | None, step_id: str) -> int | None:
    """A step's ``max_visits``, or None."""

    if project is None or not project.workflow_id:
        return None
    workflow = project_definitions(store, project.id).workflows.get(project.workflow_id)
    step = workflow.get_step(step_id) if workflow is not None else None
    return step.max_visits if step is not None else None


#: The event a task's block carries when git failed while its route was chosen.
ROUTE_UNREADABLE_EVENT = "workflow.route_unreadable"


def unreadable_route_block(store: ForemanStore, task: Task) -> Mapping[str, object] | None:
    """What a block for a route that could not be chosen recorded, or None.

    Told by the block itself, as for a cap: the latest ``route_unreadable``
    event names the step the task is parked at and the reason it is blocked
    with. The step finished; unblocking chooses its route again instead of
    running the step once more.
    """

    if task.status != "blocked" or not task.workflow_current_step:
        return None
    events = [e for e in store.list_events(task_id=task.id) if e.event_type == ROUTE_UNREADABLE_EVENT]
    if not events:
        return None
    latest = events[-1].payload
    # An unblock that found the route still unreadable adds to the reason.
    reason = str(latest.get("reason") or "")
    if latest.get("step") != task.workflow_current_step or not reason or not (task.blocked_reason or "").startswith(reason):
        return None
    return latest


#: The events a project limit, or a step with no model left, blocks a task with.
LIMIT_BLOCK_EVENTS = (
    "workflow.loop_limit",
    "gate.cost_exceeded",
    "gate.time_exceeded",
    "workflow.models_exhausted",
)


def limit_block(store: ForemanStore, task: Task) -> bool:
    """Whether the task is blocked by a project limit or for lack of a model.

    Told by the block itself: the latest run is the system run that recorded
    the block, and it holds one of the limit events. Such a block keeps the
    step the task was about to run and the text it carried (the engine's
    ``_block_at_step``), so unblocking carries on from there, not from the
    start.
    """

    if task.status != "blocked" or not task.workflow_current_step:
        return False
    latest = store.get_latest_run(task.id)
    if latest is None:
        return False
    return any(
        event.run_id == latest.id
        for kind in LIMIT_BLOCK_EVENTS
        if (event := store.latest_task_event(task.id, kind)) is not None
    )


#: The event a task's block carries when the time limit stopped a step that
#: changed nothing on the branch (a review).
STEP_TIMED_OUT_EVENT = "workflow.step_timed_out"

#: The event a task's block carries when a step ended for a reason that was
#: not its work: its worker was lost and the retries ran out, or the tests
#: could not be run at all. The steps before it stand.
STEP_LOST_EVENT = "workflow.step_lost"


def timed_out_step_block(store: ForemanStore, task: Task) -> str | None:
    """The step the time limit stopped and that Unblock runs again, or None.

    Told by the block itself, as for a cap: the latest ``step_timed_out``
    event names the step the task is parked at and the reason it is blocked
    with. The step changed nothing on the branch, so unblocking resumes at it
    and repeats no earlier step.

    A step lost to the infrastructure (``step_lost``) is parked and resumed
    the same way: nothing was wrong with the steps before it.
    """

    if task.status != "blocked" or not task.workflow_current_step:
        return None
    kinds = (STEP_TIMED_OUT_EVENT, STEP_LOST_EVENT)
    events = [e for e in store.list_events(task_id=task.id) if e.event_type in kinds]
    if not events:
        return None
    latest = events[-1].payload
    reason = str(latest.get("reason") or "")
    if latest.get("step") != task.workflow_current_step or not reason or not (task.blocked_reason or "").startswith(reason):
        return None
    return task.workflow_current_step
