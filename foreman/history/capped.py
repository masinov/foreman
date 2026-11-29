"""A step at its own cap (``max_visits``), and what Unblock does there (ADR-0041 section 3).

When a step is about to be entered once more past its cap, the task blocks and a
person decides. The ``workflow.step_cap`` event records which frozen files were
touched at that moment (``touched``), at a step that freezes: it is the step
that judges a change to them, so a person's acceptance can stand for its
decision. At any other step the list is empty. Unblock then runs the capped step once
more, with the text it was carrying, unless every one of these holds:

- the cap's list of touched files is not empty (an older event without one
  counts as empty);
- a person's acceptance (``human.frozen_accepted``) made after the block covers
  every file on it;
- no frozen file is touched now;
- for a planner (a role whose record is a plan), a plan has been applied.

Then the person's acceptance is the step's decision, and the task goes where
the step's own end would take it, the route chosen by facts as after the step
(sprint 71, FOR-128 review: a step that was never accepted was skipped). A git
error while deciding leaves the task blocked, the acceptance kept: the step
never runs over an acceptance because git could not answer.

It lives below the engine and the mutations, which both use it: the engine
words the block's reason, and Unblock decides.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..definitions.workflows import WorkflowDefinition
from ..domain.frozen import FROZEN_ACCEPTED_EVENT, normal_path
from ..domain.models import Event, Project, Task
from ..repo.frozen import judge_touched
from ..repo.git import GitError
from .plans import PLAN_KIND, applied_plan_run_ids
from .routes import RouteChoice, resolve_route

#: The event a step's own cap blocks a task with.
STEP_CAP_EVENT = "workflow.step_cap"

#: The trigger whose route a capped step goes on by: its own end.
DONE_TRIGGER = "completion:done"


def records_plan(role: Any) -> bool:
    """Whether a role's step returns a plan: a planner, which must have applied one to be passed."""

    record = getattr(getattr(role, "completion", None), "record", None)
    return record is not None and getattr(record, "kind", None) == PLAN_KIND


def touched_at_cap(repo_path: str, task: Task, default_branch: str) -> list[str]:
    """The frozen files touched as the step is capped, for its event.

    Judged by content; when git cannot say, what the task last recorded as
    touched (a cap must block whatever git answers).
    """

    if not task.frozen:
        return []
    try:
        return judge_touched(repo_path, task, default_branch)
    except GitError:
        return [touch.path for touch in task.frozen.touched]


def route_past_cap(
    workflow: WorkflowDefinition,
    project: Project,
    task: Task,
    step: str,
    *,
    store: Any,
    plan_applied: bool | None = None,
    frozen_touched: bool | None = None,
) -> tuple[str | None, RouteChoice | None]:
    """The step the capped step's own end leads to, and the choice when facts chose it.

    ``plan_applied`` and ``frozen_touched`` answer those facts instead of
    reading them: the block's reason names the step as it will be once the
    change is accepted. ``None`` for the step when no route leads to another
    step. Raises ``GitError`` when a fact needs git and git cannot say, and
    ``ValueError`` for a fact that cannot be read.
    """

    transition, choice = resolve_route(
        workflow, project, task, step, DONE_TRIGGER, store=store,
        plan_applied=plan_applied, frozen_touched=frozen_touched,
    )
    if transition is None or not transition.to_step or workflow.get_step(transition.to_step) is None:
        return None, None
    return transition.to_step, choice


def cap_words(
    touched: Sequence[str], *, after_step: str | None, needs_plan: bool
) -> str:
    """What Unblock does at a capped step, added to the cap's reason.

    Accepting is offered only when frozen files are touched, and only when an
    acceptance could take the task past the step (a planner that never applied
    a plan runs again whatever is accepted). ``after_step`` is the step the
    facts lead to once the change is accepted; when they cannot be read, none
    is named.
    """

    if not touched:
        return " Unblock runs the step once more, with what it was given."
    files = ", ".join(touched)
    if needs_plan:
        return (
            f" Frozen files changed since they were frozen: {files}. No plan has been applied yet, "
            "so Unblock runs the step once more, whether or not the change is accepted."
        )
    after = f"go on to step {after_step!r}" if after_step else "go on as the step's own end would"
    return (
        f" Frozen files changed since they were frozen: {files}. Accept the change to every one of "
        f"them, then unblock, to {after}, as the step's own `accept` would; unblock without "
        "accepting them all (or after restoring them) to run the step once more."
    )


def settled_words(files: Sequence[str]) -> str:
    """What the step after a capped one is given when a person's acceptance took the task past it."""

    return (
        f"A person accepted the change to the frozen files {', '.join(files)} as it is: the frozen "
        "checks are now what the branch holds. Make them pass; do not edit them again."
    )


@dataclass(frozen=True, slots=True)
class PastCap:
    """What Unblock does at a capped step."""

    #: The step the task goes on to; ``None``: the capped step runs once more.
    to_step: str | None = None
    #: The route's choice when facts chose it, for the Activity.
    choice: RouteChoice | None = None
    #: The files the person accepted that take the task past the step.
    accepted: tuple[str, ...] = ()
    #: Why the task stays blocked (git could not say); ``None`` otherwise.
    blocked: str | None = None


def _cap_event(events: Sequence[Event], step: str) -> int | None:
    for index in range(len(events) - 1, -1, -1):
        if events[index].event_type == STEP_CAP_EVENT:
            return index if events[index].payload.get("step") == step else None
    return None


def accepted_since(events: Sequence[Event], index: int) -> set[str]:
    """The files a person accepted after the event at ``index``, as compared paths."""

    accepted: set[str] = set()
    for event in events[index + 1:]:
        if event.event_type == FROZEN_ACCEPTED_EVENT:
            accepted.update(normal_path(str(path)) for path in event.payload.get("files") or [])
    return accepted


def past_cap(
    store: Any,
    project: Project,
    workflow: WorkflowDefinition,
    roles: Mapping[str, Any],
    task: Task,
    step: str,
    *,
    judge: Callable[[str, Task, str], list[str]] = judge_touched,
) -> PastCap:
    """What Unblock does at ``step``, where its own cap blocks ``task`` (see the module).

    ``judge`` reads which frozen files are touched now (the content rule of
    ``repo/frozen.py``; a caller may give its own reference to it).
    """

    events = store.list_events(task_id=task.id)
    index = _cap_event(events, step)
    step_def = workflow.get_step(step)
    if index is None or step_def is None:
        return PastCap()
    touched = [normal_path(str(path)) for path in events[index].payload.get("touched") or []]
    if not touched or not task.frozen:
        return PastCap()
    if not set(touched) <= accepted_since(events, index):
        return PastCap()
    if records_plan(roles.get(step_def.role)) and not applied_plan_run_ids(events):
        return PastCap()
    try:
        if judge(project.repo_path, task, project.default_branch):
            return PastCap()
        to_step, choice = route_past_cap(workflow, project, task, step, store=store)
    except GitError as exc:
        return PastCap(
            blocked=(
                f"Unblock could not tell whether the accepted change still holds ({exc}); "
                "the task stays blocked, and the acceptance is kept: unblock again."
            )
        )
    except ValueError:
        return PastCap()
    if to_step is None:
        return PastCap()
    return PastCap(to_step=to_step, choice=choice, accepted=tuple(touched))


__all__ = [
    "DONE_TRIGGER",
    "STEP_CAP_EVENT",
    "PastCap",
    "accepted_since",
    "cap_words",
    "past_cap",
    "records_plan",
    "route_past_cap",
    "settled_words",
    "touched_at_cap",
]
