"""A task's moves through its workflow, on record (ADR-0053 decision 2).

A **transition** is one move of a workflow instance from a step to a step:
the two steps, the outcome that fired it, who made it, the actor, a reason,
the subject (the commit the move is about, or ``NO_COMMIT``), the run whose outcome it was,
the visit's number and when. For a route a condition chose: the facts that
held, with their values as they were, and the step the default route would
have gone to. And the records of the ledger its outcome was read from, by
id (``rested_on``, ``domain/outcome_facts.py``).

``move_task`` is the one function that changes the step a task, or a
sprint's instance, is at (ADR-0053 decision 1: one kind of workflow, at the
task and above it). It sets the step on its owner in memory and queues the
transition on it; the store writes the step and the queued rows in one
transaction (``TaskStore`` for a task, ``WorkflowInstanceStore`` for a
sprint's place), and writes the step only with them. Nothing else assigns
``workflow_current_step``: ``tests/test_transitions.py`` reads the source
for any other writer.

A step is a step's id, or ``None``: the task is at no step (before its first
step, after its end, or blocked to start its workflow over).

The rows are a ledger: nothing deletes or changes one, and pruning old runs
and events leaves them (a row keeps its run's id when the run is gone).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from .models import utc_now_text

if TYPE_CHECKING:  # pragma: no cover
    from .models import Task
    from .workflow_instances import SprintPlace

#: The step's own outcome chose the move: a declared route, the end of the
#: workflow, a block for an end no route handles, a step run again. A
#: person's answer at a gate is the gate's outcome, with the person named.
STEP = "step"
#: A project setting answered in a person's place (``merge_approval=auto``),
#: with the setting and its value named.
POLICY = "policy"
#: A person moved the task where no step's outcome led: a block, an unblock
#: that starts the workflow over or resumes elsewhere, a close by hand, a
#: cancel, a reopen, a move to a step (``foreman task move``), a merge waiver.
#: It names the person and the reason given, or the action's name; a move to
#: a step and a waiver also where the task's last outcome had led and each
#: check passed over (``domain/merge_checks.py``).
OVERRIDE = "override"

#: Who can make a move: a closed list, held by the table's check too.
MADE_BY: tuple[str, ...] = (STEP, POLICY, OVERRIDE)

#: The kind of owner a task's instance has.
TASK_OWNER = "task"
#: The kind of owner a sprint's instance has.
SPRINT_OWNER = "sprint"

#: A move's subject when the task has no commit: no branch, no merge on
#: record (``history/subjects.py`` ``move_subject``). Written as it is, so a
#: move about no commit is told from one written before moves named their
#: subject, whose subject is empty (``NULL``). Not a sha: no hex digit spells it.
NO_COMMIT = "no-commit"


def commit_of(subject: str | None) -> str | None:
    """The commit a move's subject names, or ``None`` (no commit, or none recorded)."""

    return subject if subject and subject != NO_COMMIT else None


#: What a move can name as what its outcome was read from: a fact, or a move
#: that counted as one (a setting's approval, a check a person passed over).
FACT_REF = "fact"
MOVE_REF = "move"


def fact_ref(fact_id: str) -> dict[str, str]:
    """A fact of the ledger, as a move names it."""

    return {"kind": FACT_REF, "id": fact_id}


def move_ref(transition_id: str) -> dict[str, str]:
    """A move of the ledger, as another move names it."""

    return {"kind": MOVE_REF, "id": transition_id}


class TransitionError(ValueError):
    """A move that cannot be recorded as asked."""


@dataclass(frozen=True, slots=True)
class Transition:
    """One move of a task from a step to a step."""

    id: str
    project_id: str
    owner_kind: str
    owner_id: str
    from_step: str | None
    to_step: str | None
    outcome: str
    made_by: str
    at: str
    actor: str | None = None
    reason: str | None = None
    subject: str | None = None
    run_id: str | None = None
    visit: int | None = None
    #: For a route a condition chose: the facts that held and their values
    #: as they were (``history/routes.py`` ``route_facts``).
    facts: Mapping[str, Any] | None = None
    #: For a route a condition chose: where the default route would have gone.
    default_step: str | None = None
    #: For a person's move to a step or a waiver: where the task's last
    #: outcome had led (``step``, ``outcome``, and the task's ``status``).
    led_to: Mapping[str, Any] | None = None
    #: For a person's move to a step or a waiver: each check passed over,
    #: as ``PassOver.as_dict`` records it (``domain/merge_checks.py``).
    passed_over: tuple[Mapping[str, Any], ...] | None = None
    #: The records its outcome was read from, each ``{"kind", "id"}``
    #: (:func:`fact_ref`, :func:`move_ref`); empty when it was read from none.
    #: ``None`` only on a row written before moves named them (migration 86).
    rested_on: tuple[Mapping[str, str], ...] | None = None
    #: The workflow instance the move belongs to; the store fills it in, in
    #: the transaction that writes the row (none before the task's first step).
    instance_id: str | None = None
    #: The order the ledger lists a task's moves in; the store numbers it.
    seq: int | None = field(default=None, compare=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "seq": self.seq,
            "instance_id": self.instance_id,
            "from_step": self.from_step,
            "to_step": self.to_step,
            "outcome": self.outcome,
            "made_by": self.made_by,
            "actor": self.actor,
            "reason": self.reason,
            "subject": self.subject,
            "run_id": self.run_id,
            "visit": self.visit,
            "facts": dict(self.facts) if self.facts is not None else None,
            "default_step": self.default_step,
            "led_to": dict(self.led_to) if self.led_to is not None else None,
            "passed_over": (
                [dict(entry) for entry in self.passed_over] if self.passed_over is not None else None
            ),
            "rested_on": [dict(ref) for ref in self.rested_on] if self.rested_on is not None else None,
            "at": self.at,
        }


@dataclass(frozen=True, slots=True)
class RouteRecord:
    """What a route a condition chose leaves on its transition."""

    facts: Mapping[str, Any]
    default_step: str | None


def move_task(
    task: "Task | SprintPlace",
    to_step: str | None,
    *,
    made_by: str,
    outcome: str,
    actor: str | None = None,
    reason: str | None = None,
    subject: str | None = None,
    run_id: str | None = None,
    route: RouteRecord | None = None,
    again: bool = False,
    led_to: Mapping[str, Any] | None = None,
    passed_over: tuple[Mapping[str, Any], ...] | None = None,
    rested_on: Iterable[Mapping[str, str]] = (),
) -> Transition | None:
    """Move ``task`` (a task, or a sprint's place) to ``to_step`` and queue the move's transition on it.

    The store writes the step with the queued rows, in one transaction. The
    engine putting a task back at the step it is at is no move, and nothing
    is queued; ``again`` says the step's outcome sent it to the same step
    (a route back to itself, or the step run again with another model). A
    move a person or a setting makes is always recorded, even when the step
    stays the same (an unblock that starts the workflow over leaves the task
    at no step, as its block did).

    ``actor`` names the person for a gate's answer and an override, and the
    setting with its value for a policy (``merge_approval=auto``).
    ``led_to`` and ``passed_over`` are an override's: where the task's last
    outcome had led, and the checks the person passed over. ``rested_on``
    names the records of the ledger the outcome was read from
    (``domain/outcome_facts.py``): none, unless the caller says so.
    """

    if made_by not in MADE_BY:
        raise TransitionError(f"Who made a move is one of {', '.join(MADE_BY)}, not {made_by!r}.")
    if made_by == POLICY and not actor:
        raise TransitionError("A move a setting made names the setting and its value.")
    if made_by == OVERRIDE and not actor:
        raise TransitionError("A person's move names the person.")
    from_step = task.workflow_current_step
    if made_by == STEP and from_step == to_step and not again:
        return None
    if (led_to is not None or passed_over) and made_by != OVERRIDE:
        raise TransitionError("Only a person's move records where the outcome led and what it passed over.")
    transition = Transition(
        id=f"tr-{uuid4().hex}",
        project_id=task.project_id,
        owner_kind=task.owner_kind,
        owner_id=task.owner_id,
        from_step=from_step,
        to_step=to_step,
        outcome=outcome,
        made_by=made_by,
        at=utc_now_text(),
        actor=actor,
        reason=reason,
        subject=subject,
        run_id=run_id,
        # The number of the visit it leaves, never the cap's count (FOR-F120).
        visit=task.visit_number(from_step),
        facts=route.facts if route is not None else None,
        default_step=route.default_step if route is not None else None,
        led_to=dict(led_to) if led_to is not None else None,
        passed_over=tuple(dict(entry) for entry in passed_over) if passed_over else None,
        rested_on=tuple(dict(ref) for ref in rested_on),
    )
    task.workflow_current_step = to_step
    task.pending_moves.append(transition)
    return transition
