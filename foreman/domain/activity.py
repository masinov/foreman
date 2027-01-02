"""What a sprint's activity lists, and which of it is a problem.

A sprint's activity is what happened to each of its tasks: each run that did
work (an agent's step, tests, a review, a person's decision at a gate, a
merge, a block), each record the engine kept on a task (a step stopped, a
run recovered), and what a person did to a task by hand (closed it,
cancelled it, blocked, unblocked or reopened it). Left out: runs that only keep a record (a task
filed or cancelled, the step that marks a task done, the
holder of a change to a task that never ran, whose event is the row) and gate runs a person
did not decide (Foreman approving by the project's setting, or a gate asking
a person, whose answer is listed). A task's own Activity lists at least what
the sprint's lists about it. The sprint's and the project's own records are
not on any task (ADR-0037).

A problem is what sent a task back or stopped it: a send-back, a failure, a
merge conflict, a block, a cancel.
"""

from __future__ import annotations

from dataclasses import dataclass

from .ci import CI_EVENTS
from .mandates import MANAGER_ACTOR

#: Roles whose runs only keep a record.
RECORD_ROLES: frozenset[str] = frozenset({"_builtin:mark_done"})

#: Outcomes of runs that only keep a record: a task filed or cancelled (the
#: cancel is listed from the person's own event, with who and why).
RECORD_OUTCOMES: frozenset[str] = frozenset({"file", "created", "cancel"})

#: The gate role: listed only when a person decided at it.
GATE_ROLE = "_builtin:human_gate"

#: What a person does to a task by hand, as the sprint's activity calls it.
HAND_EVENTS: dict[str, str] = {
    "human.task_completed": "closed",
    "human.task_cancelled": "cancelled",
    "human.task_blocked": "blocked",
    "human.task_unblocked": "unblocked",
    "human.task_reopened": "reopened",
    "human.merge_corrected": "merge corrected",
    "human.frozen_accepted": "accepted a frozen change",
    # A change of the project's policy let the task go from its gate (FOR-F6).
    "human.gate_released": "released from its gate",
}

#: The step that merges a task.
MERGE_ROLE = "_builtin:merge"

#: Outcomes that send a task back or stop it.
PROBLEM_OUTCOMES: frozenset[str] = frozenset(
    {"steer", "deny", "denied", "changes_requested", "request_changes",
     "error", "failure", "failed", "conflict", "blocked", "cancelled"}
)

#: Run statuses that mean the run did not finish.
PROBLEM_STATUSES: frozenset[str] = frozenset({"failed", "killed"})

#: Who did a row, as the activity's By filter names them: ``user`` for what
#: a person did (by hand, at a gate, through a channel), ``manager`` for what
#: the manager in charge did in the same places, ``foreman`` for the
#: engine's own steps (tests, a merge, a gate decided by setting), and an
#: agent's role id for its work.
BY_USER = "user"
BY_MANAGER = "manager"
BY_FOREMAN = "foreman"

#: Backends and roles through which a person acts.
USER_BACKENDS: frozenset[str] = frozenset({"human", "dashboard", "cli", "api"})
USER_ROLES: frozenset[str] = frozenset({"human"})

#: Backends of the engine's own steps, and the prefix of its built-in roles.
ENGINE_BACKENDS: frozenset[str] = frozenset({"builtin", "orchestrator", "engine"})
BUILTIN_PREFIX = "_builtin:"


@dataclass(frozen=True)
class WhoRule:
    """How a row's ``who`` is told: the words for a person, the manager and the engine, and what marks each."""

    user: str
    manager: str
    foreman: str
    user_backends: tuple[str, ...]
    user_roles: tuple[str, ...]
    engine_backends: tuple[str, ...]
    builtin_prefix: str
    #: How the manager in charge is recorded, where a person would be.
    manager_actor: str


#: The rule the sprint's activity uses.
WHO = WhoRule(
    user=BY_USER,
    manager=BY_MANAGER,
    foreman=BY_FOREMAN,
    user_backends=tuple(sorted(USER_BACKENDS)),
    user_roles=tuple(sorted(USER_ROLES)),
    engine_backends=tuple(sorted(ENGINE_BACKENDS)),
    builtin_prefix=BUILTIN_PREFIX,
    manager_actor=MANAGER_ACTOR,
)


# A task's own steps (its Activity table): every run of the task but those
# that are not a step of it. The step that marks a task done only closes
# it after the merge. Every record the engine kept on the task (its role: a
# block, a step stopped, a run recovered) is about the task and is listed;
# it is not an attempt at its step (ADR-0037).

#: Roles whose runs are not one of the task's steps.
NOT_STEP_ROLES: frozenset[str] = frozenset({"_builtin:mark_done"})

#: The role of the engine's own records.
ENGINE_RECORD_ROLE = "_builtin:orchestrator"

#: Where a step that made no commit of its own says which commit it was
#: about: the event, and the field of it that holds the commit.
STEP_COMMIT_EVENTS: tuple[tuple[str, str], ...] = (
    ("engine.test_run", "head_sha"),
    ("engine.command_run", "head_sha"),
    ("engine.merge", "sha"),
)

#: Where a test step says how many tests ran: the event, and its field.
STEP_REPORT_EVENT: tuple[str, str] = ("engine.test_run", "report")


# A project's Activity (docs/design/look/11-activity.html): what happened to
# its sprints, its tasks and its findings, the pauses and blocks put on its
# work, and its worker. The one who did it is written ``foreman`` for the
# engine, ``agent:<role>`` for an agent, ``manager`` for the manager, ``human``
# for a person whose name was not kept, and else as the record names a person.

#: The parts it is filtered by. ``steps`` are the runs that only move a task
#: on (developed, tested, reviewed); what is decided or lands is ``tasks``.
PARTS: tuple[str, ...] = ("sprints", "tasks", "steps", "findings", "holds", "worker")


@dataclass(frozen=True)
class FeedRule:
    """Which rows a project's Activity has, and who the engine and a person are in them."""

    skip_roles: tuple[str, ...]
    skip_outcomes: tuple[str, ...]
    gate_role: str
    answer_role: str
    merge_role: str
    #: The engine's own records on a task, and which of them are left out.
    record_role: str
    record_outcomes: tuple[str, ...]
    #: Outcomes of a run that are the task's news and not only a step's.
    task_outcomes: tuple[str, ...]
    hand_events: tuple[str, ...]
    finding_events: tuple[str, ...]
    engine_backends: tuple[str, ...]
    person_backends: tuple[str, ...]
    #: The surfaces a change comes through. A run by one did nothing: it only
    #: holds the event of a change made to a task that had not run, and that
    #: event, or the task filed, is the row.
    channel_backends: tuple[str, ...]
    builtin_prefix: str
    engine_names: tuple[str, ...]
    #: What was recorded for a person where no name was given: the channel.
    unnamed: tuple[str, ...]
    #: How the manager in charge is recorded (ADR manager-in-charge), which of
    #: its decisions have a row of their own already, and what becomes of its mandate.
    manager_actor: str
    own_row_decisions: tuple[str, ...]
    mandate_events: tuple[str, ...]
    #: What became of CI on the default branch: it failed, passed again, was put aside.
    ci_events: tuple[str, ...]


#: The rule every surface uses. Records of a route taken, a document that
#: changed or files frozen are on the task's own Activity alone.
FEED = FeedRule(
    skip_roles=tuple(sorted(RECORD_ROLES | {"_builtin:route"})),
    skip_outcomes=tuple(sorted(RECORD_OUTCOMES)),
    gate_role=GATE_ROLE,
    answer_role="_builtin:answer",
    merge_role=MERGE_ROLE,
    record_role=ENGINE_RECORD_ROLE,
    record_outcomes=("noted", "success"),
    task_outcomes=("ask", "blocked"),
    hand_events=(
        *HAND_EVENTS,
        "human.task_accepted",
        "human.task_declined",
    ),
    finding_events=(
        "finding.reported",
        "finding.accepted",
        "finding.declined",
        "finding.marked_duplicate",
        "finding.decision_undone",
    ),
    engine_backends=tuple(sorted(ENGINE_BACKENDS)),
    person_backends=("human",),
    channel_backends=("api", "cli", "dashboard", "engine", "policy", "signal"),
    builtin_prefix=BUILTIN_PREFIX,
    engine_names=("engine", "foreman", "orchestrator", "builtin"),
    unnamed=("", "api", "cli", "dashboard", "human", "unknown"),
    manager_actor=MANAGER_ACTOR,
    own_row_decisions=("accept_findings", "decline_findings", "activate_sprint", "finish_sprint"),
    mandate_events=("mandate.given", "mandate.changed", "mandate.ended"),
    ci_events=CI_EVENTS,
)
