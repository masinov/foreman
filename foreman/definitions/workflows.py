"""Workflow loader support for Foreman."""

from __future__ import annotations

import hashlib
import json
import tomllib
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .roles import RoleDefinition, WriteScope, scopes_may_overlap, write_scope_text
from .routes import CHANGE_FACTS, FROZEN_TOUCHED, VISITS, FactError, parse_fact, project_route_errors
from ..domain.errors import ForemanError
from ..domain.facts import PERSON_SAID
from ..domain.hand_merge import MERGE_ROLE
from ..domain.merge_requirements import (
    MERGE_APPROVED,
    TESTS_PASSED,
    MergeRequirement,
    MergeRequirementError,
    level_meets,
    parse_requirement,
    requires_tests,
)
from ..domain.resources import ResourceError, clean_resource_name
from ..data import WORKFLOWS_DIR, definition_files, definition_text


# Outcome contracts for built-in steps. Agent roles declare their own
# outcomes in TOML (``[completion] outcomes``); callers pass those through
# ``role_outcomes`` so the validator never hardcodes role ids.
_BUILTIN_OUTCOMES: dict[str, set[str]] = {
    "_builtin:merge": {"success", "failure", "conflict", "updated"},
    "_builtin:run_tests": {"success", "failure", "conflict"},
    # A command the step names (ADR-0053 decision 4): 0 is success, anything
    # else, a timeout included, is failure.
    "_builtin:command": {"success", "failure"},
    "_builtin:mark_done": {"success"},
    # human_gate emits the human's decision (approve/deny/steer) as workflow outcome
    "_builtin:human_gate": {"approve", "deny", "steer"},
    "_builtin:orchestrator": {"done", "blocked", "error"},
    # A routing step has no agent; its outcome is always ``go``, and the
    # routes from it are chosen by facts (ADR-0041).
    "_builtin:route": {"go"},
    # A sprint's steps (ADR-0053 decision 1): its tasks, run to their end,
    # and the close.
    "_builtin:run_tasks": {"done"},
    "_builtin:close_sprint": {"success"},
    # A step that creates tasks in its owner sprint (ADR-0053 decision 5):
    # ``created`` when it made them, ``capped`` when its cap (``max_tasks``)
    # leaves no room for them and it made none.
    "_builtin:create_tasks": {"created", "capped"},
}

#: The outcome of a step of a sprint's workflow that ends at its cap: a
#: creating step whose ``max_tasks`` leaves no room, or a step entered more
#: often than its ``max_visits`` since a person last decided (ADR-0053
#: decisions 1 and 5). The workflow routes it, to a gate for a person.
CAPPED = "capped"

#: The step that runs its owner's tasks to their end (ADR-0053 decision 1).
RUN_TASKS_ROLE = "_builtin:run_tasks"
#: The step that closes a sprint: what completing a sprint does (ADR-0025, ADR-0036, ADR-0037, ADR-0040).
CLOSE_SPRINT_ROLE = "_builtin:close_sprint"
#: The step that creates tasks in its owner sprint, under a cap (ADR-0053 decision 5).
CREATE_TASKS_ROLE = "_builtin:create_tasks"
#: The step where a person, or a project's policy in their place, decides.
HUMAN_GATE_ROLE = "_builtin:human_gate"
#: The command step and the test step: in a sprint's workflow, a check of the
#: default branch's head, run in a tree of its own.
COMMAND_ROLE = "_builtin:command"
RUN_TESTS_ROLE = "_builtin:run_tests"
#: The steps a sprint's workflow may name as a check a creating step reads the failure of.
CHECK_ROLES: frozenset[str] = frozenset({COMMAND_ROLE, RUN_TESTS_ROLE})
#: The step kinds only a sprint's workflow has: a workflow with one of them is a sprint's.
SPRINT_ONLY_ROLES: frozenset[str] = frozenset({RUN_TASKS_ROLE, CLOSE_SPRINT_ROLE})
#: The step kinds a sprint's workflow may have for now: an agent's step at
#: the sprint's level is not built (ADR-0053 decision 1).
SPRINT_STEP_ROLES: frozenset[str] = frozenset(
    {RUN_TASKS_ROLE, CLOSE_SPRINT_ROLE, "_builtin:human_gate", CREATE_TASKS_ROLE, *CHECK_ROLES}
)
#: Who owns an instance of a workflow, told from its steps.
TASK_OWNER = "task"
SPRINT_OWNER = "sprint"


def review_kinds(workflow: WorkflowDefinition, roles: Mapping[str, RoleDefinition]) -> frozenset[str]:
    """The kinds of review (``code``, ``security``) the workflow's deciding steps perform.

    Read from what each step's role declares (``[completion] review_kind``),
    so a project's own workflow with a security reviewer under any step or
    workflow id asks for a security review as the shipped one does.
    """

    kinds: set[str] = set()
    for step in workflow.steps:
        role = roles.get(step.role)
        if role is not None and role.completion.output.extract_decision:
            kinds.add(role.completion.review_kind)
    return frozenset(kinds)


def legacy_merge_requirements(
    workflow: WorkflowDefinition,
    roles: Mapping[str, RoleDefinition],
) -> tuple[MergeRequirement, ...]:
    """The requirements the old guard rules applied to a merge step that declares none.

    THIS IS THE ONLY PLACE THE OLD GUARD RULES REMAIN (ADR-0053 decision 3,
    FOR-284). A stored workflow (a project's or the workspace's own, ADR-0024,
    or a pinned workflow instance written before merge steps declared
    ``requires``) whose ``_builtin:merge`` step omits ``requires`` is given
    these requirements when it is loaded, and saving the workflow writes
    them out.

    Whether a security review is one of them is read from the roles, so a
    step whose role is not among ``roles`` is refused
    (:class:`WorkflowLoadError`): what it reviews cannot be told, and a
    security review must not be left out unsaid (FOR-F231).
    """

    untold = [
        step for step in workflow.steps if not step.role.startswith("_builtin:") and step.role not in roles
    ]
    if untold:
        named = ", ".join(f"{step.id!r} (role {step.role!r})" for step in untold)
        raise WorkflowLoadError(
            f"{workflow.source_path}: a {MERGE_ROLE} step declares no `requires`, and what it "
            f"required before merge steps declared it cannot be told without the roles of the "
            f"steps {named}: load the workflow with its roles, or declare `requires`."
        )
    reqs: list[MergeRequirement] = [
        MergeRequirement("tests_passed"),
        MergeRequirement("code_review"),
    ]
    if "security" in review_kinds(workflow, roles):
        reqs.append(MergeRequirement("security_review"))
    return tuple(reqs)


class WorkflowLoadError(ForemanError):
    """Raised when a workflow definition cannot be loaded or validated."""

    def __init__(self, message: str = "", *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True, slots=True)
class TaskTemplate:
    """One task a ``_builtin:create_tasks`` step creates, as its workflow declares it (ADR-0053 decision 5)."""

    title: str
    task_type: str = "feature"
    description: str | None = None
    criteria: str | None = None
    labels: tuple[str, ...] = ()
    #: The workflow the task names; none: the project's rules or its workflow choose.
    workflow: str | None = None


@dataclass(slots=True)
class WorkflowStep:
    """One named workflow step.

    ``policy`` names the project setting that decides whether a
    ``_builtin:human_gate`` step needs a person (``human``) or auto-approves
    (``auto``). Gate steps without a policy always wait for a person.
    ``max_visits`` caps how many times a task may enter the step.
    """

    id: str
    role: str
    policy: str | None = None
    #: A cap on visits: the task is blocked instead of entering the step a
    #: further time (ADR-0041 section 3). ``None`` is no cap of its own.
    max_visits: int | None = None
    #: The step freezes the files its own commits changed when it completes
    #: without an error (ADR-0041 section 3).
    freeze: bool = False
    #: The resources the step needs, by name (ADR-0051 decision 9): the
    #: engine takes all of them before the step starts and gives them back
    #: when it ends. Checked against what a project may use where the
    #: workflow is loaded for one (``foreman.definitions.needs``).
    needs: tuple[str, ...] = ()
    #: The command a ``_builtin:command`` step runs (ADR-0053 decision 4):
    #: one line, given to the shell of the place it runs in, as the project's
    #: test command is. Only that step has one, and it must.
    command: str | None = None
    #: The command's wall-clock limit in seconds; 0 is no limit. ``None`` is
    #: the default (``engine.builtins.command``).
    timeout_seconds: int | None = None
    #: A creating step's cap: the most tasks it creates in one instance
    #: (ADR-0053 decision 5). Required there; refused anywhere else.
    max_tasks: int | None = None
    #: The tasks a creating step makes from its own declaration.
    tasks: tuple[TaskTemplate, ...] = ()
    #: Or the check (a command or test step) whose recorded failure it makes one fix task from.
    from_failure: str | None = None
    #: Named merge requirements declared on a ``_builtin:merge`` step (ADR-0053 decision 3).
    #: ``None`` on a non-merge step; on a stored merge step that omits ``requires``,
    #: filled on load by :func:`legacy_merge_requirements`.
    requires: tuple[MergeRequirement, ...] | None = None


@dataclass(slots=True)
class WorkflowTransition:
    """One directed workflow edge."""

    from_step: str
    trigger: str
    to_step: str
    carry_output: bool = False
    #: Facts that must all hold for this route (``foreman.definitions.routes``);
    #: none makes it the default of its step and trigger.
    when: tuple[str, ...] = ()


@dataclass(slots=True)
class WorkflowGate:
    """One workflow gate declaration."""

    trigger: str
    action: str
    message: str


@dataclass(slots=True)
class WorkflowFallback:
    """Fallback behavior when no transition matches."""

    action: str
    message: str


@dataclass(slots=True)
class WorkflowDefinition:
    """One declarative workflow loaded from TOML.

    The engine knows a step by its role and by the edges the workflow draws,
    never by its id: a workflow may call its steps anything
    (:meth:`steps_of_role`, :meth:`merge_conflict_steps`,
    :func:`review_kinds`).
    """

    id: str
    name: str
    methodology: str
    steps: tuple[WorkflowStep, ...]
    transitions: tuple[WorkflowTransition, ...]
    gates: tuple[WorkflowGate, ...]
    fallback: WorkflowFallback | None
    source_path: Path

    @property
    def entry_step(self) -> str:
        """Return the workflow entry step."""

        return self.steps[0].id

    @property
    def owner_kind(self) -> str:
        """Whose workflow this is: ``sprint`` when it has a tasks step or a close, else ``task``.

        Told by the steps' roles (ADR-0053 decision 1): a sprint's workflow
        runs its tasks and closes it; a task's may contain neither.
        """

        return SPRINT_OWNER if any(step.role in SPRINT_ONLY_ROLES for step in self.steps) else TASK_OWNER

    @property
    def is_sprint_workflow(self) -> bool:
        return self.owner_kind == SPRINT_OWNER

    def steps_of_role(self, role_id: str) -> tuple[WorkflowStep, ...]:
        """The steps that run one role, in the workflow's order."""

        return tuple(step for step in self.steps if step.role == role_id)

    @property
    def has_merge_step(self) -> bool:
        """Whether a task of this workflow ends through a merge: it has a ``_builtin:merge`` step.

        Told by the step's role, never its id. A workflow without one is
        sound (ADR-0053 decision 4): its tasks end without a merge, and
        their branches are kept as what they produced.
        """

        return bool(self.steps_of_role(MERGE_ROLE))

    @property
    def merge_requires(self) -> tuple[MergeRequirement, ...]:
        """The declared requirements of this workflow's merge step(s), in declaration order."""

        seen: dict[str, MergeRequirement] = {}
        for step in self.steps_of_role(MERGE_ROLE):
            for req in step.requires or ():
                if req.name not in seen:
                    seen[req.name] = req
        return tuple(seen.values())

    def untested_merge_errors(self) -> list[str]:
        """What is missing where a merge step's ``requires`` leaves out the tests; empty when none does.

        A merge always rests on passed tests (ADR-0053 decision 4). A workflow
        that says otherwise is refused when it is saved, and for a task that
        starts (``definitions/workflow_choice.py``).
        """

        return [
            f"step {step.id!r}: requires does not name {TESTS_PASSED!r}, and a merge always rests "
            f"on passed tests: add {TESTS_PASSED!r} to its requires."
            for step in self.steps_of_role(MERGE_ROLE)
            if step.requires is not None and not requires_tests(step.requires)
        ]

    def unapproved_merge_errors(self) -> list[str]:
        """Where a merge step requires an approval no gate can give; empty when each can be met.

        ``merge_approved`` is met only by a decision at one of the merge's own
        gates (:meth:`merge_gates`), and a gate gives a person's word at most.
        A task of a workflow without such a gate would stop at its merge for
        good, so the workflow is refused as an untested merge is (FOR-F310).
        """

        errors: list[str] = []
        for step in self.steps_of_role(MERGE_ROLE):
            asked = next((req for req in step.requires or () if req.name == MERGE_APPROVED), None)
            if asked is None:
                continue
            where = f"step {step.id!r}: requires names {asked.to_toml()!r}"
            if not level_meets(PERSON_SAID, asked.effective_level):
                errors.append(
                    f"{where}, and a human gate's approval is {PERSON_SAID!r} at most, so no gate can "
                    f"give it: ask for {MERGE_APPROVED!r}."
                )
                continue
            if self.merge_gates(step.id):
                continue
            before = dict.fromkeys(
                repr(t.from_step) for t in self.transitions if t.to_step == step.id and t.from_step != step.id
            )
            too_early = [
                repr(gate.id)
                for gate in self.steps_of_role(HUMAN_GATE_ROLE)
                if step.id
                in self._reachable(
                    [t.to_step for t in self.routes_from(gate.id, "completion:approve")], avoiding=""
                )
            ]
            errors.append(
                f"{where}, and no gate gives that approval: a human gate ({HUMAN_GATE_ROLE}) is missing "
                f"between {' or '.join(before) or 'the steps before it'} and {step.id!r}, its "
                "completion:approve leading to the merge directly or through built-in steps alone."
                + (
                    f" An approval at {' or '.join(too_early)} is not the merge's: an agent's step or "
                    "another gate comes after it."
                    if too_early
                    else ""
                )
                + f" Add the gate, or take {MERGE_APPROVED!r} out of requires."
            )
        return errors

    def merge_requires_errors(self) -> list[str]:
        """Why a merge step's ``requires`` is refused: it leaves out the tests, or asks for what no gate gives."""

        return self.untested_merge_errors() + self.unapproved_merge_errors()

    def warnings(self) -> list[str]:
        """What the workflow's author should know, and is not refused: shown wherever it is saved or edited.

        A test step before a merge that routes no conflict: when the branch
        conflicts with the default branch there, the tests run on the branch
        as it is and only the merge step meets the conflict (FOR-F235).
        """

        merges = {step.id for step in self.steps_of_role(MERGE_ROLE)}
        return [
            f"Step {step.id!r} ({RUN_TESTS_ROLE}) has no route for a conflict: when the branch conflicts "
            "with the default branch there, the tests run on the branch as it is, and the merge step "
            f"meets the conflict. Add a completion:conflict transition from {step.id!r} to the step that "
            "reconciles the branch, with carry_output = true, to have it resolved before the tests."
            for step in self.steps_of_role(RUN_TESTS_ROLE)
            if not self.routes_from(step.id, "completion:conflict")
            and merges & self._reachable([step.id], avoiding="")
        ]

    def merge_gates(self, merge_step: str | None = None) -> frozenset[str]:
        """The human gates whose approval is the approval of the merge at ``merge_step`` (any merge: ``None``).

        The last gate before the merge: its approval leads to the merge step
        directly, or through built-in steps alone. A gate whose approval
        leads to an agent's step or to another gate (a plan's approval)
        approves what comes next there, not the merge.
        """

        merges = {
            step.id for step in self.steps_of_role(MERGE_ROLE) if merge_step is None or step.id == merge_step
        }
        return frozenset(
            gate.id
            for gate in self.steps_of_role(HUMAN_GATE_ROLE)
            if any(
                self._reaches_merge_unattended(transition.to_step, merges)
                for transition in self.transitions
                if transition.from_step == gate.id and transition.trigger == "completion:approve"
            )
        )

    def merge_conflict_steps(self) -> frozenset[str]:
        """The steps a merge conflict sends a task back to: where its branch is reconciled.

        Read from the workflow's edges: the target of every ``completion:conflict``
        transition out of a ``_builtin:merge`` or ``_builtin:run_tests`` step. A task's
        branch is brought up to date with the default branch before each of these steps runs.
        """

        sources = {step.id for step in self.steps if step.role in {MERGE_ROLE, RUN_TESTS_ROLE}}
        return frozenset(
            transition.to_step
            for transition in self.transitions
            if transition.from_step in sources and transition.trigger == "completion:conflict"
        )

    def merges_left_out(self, from_step: str | None, to_step: str) -> tuple[WorkflowStep, ...]:
        """The merge steps a move of a task from ``from_step`` to ``to_step`` leaves out.

        Read from the graph, never from a step's id: a merge step is left
        out when it lies between the two and is not behind the task, that
        is when ``to_step`` comes after the merge (a merge's success leads
        to it) and the task cannot reach ``to_step`` from ``from_step``
        without passing through that merge. ``from_step`` ``None`` (no step:
        before the first, or blocked to start over) is the entry step. A
        move to the merge step itself leaves nothing out, and a task already
        after the merge (``from_step`` reaches ``to_step`` around it) leaves
        nothing out either. A step the entry reaches without the merge is
        before it, even when a step after the merge leads back to it (a
        workflow that sends a task back once merged): a move there, a move
        backwards, leaves nothing out. Whether the merge is on record
        already is the caller's to read.
        """

        start = from_step if from_step and self.get_step(from_step) is not None else self.entry_step
        left_out: list[WorkflowStep] = []
        for merge in self.steps_of_role(MERGE_ROLE):
            if to_step == merge.id or to_step in self._reachable([self.entry_step], avoiding=merge.id):
                continue
            after = self._reachable(
                [
                    t.to_step
                    for t in self.transitions
                    if t.from_step == merge.id and t.trigger == "completion:success"
                ],
                avoiding=merge.id,
            )
            if to_step in after and to_step not in self._reachable([start], avoiding=merge.id):
                left_out.append(merge)
        return tuple(left_out)

    def steps_from(self, step_id: str | None) -> tuple[WorkflowStep, ...]:
        """The step a task is at and every one its routes can still lead to, in the file's order.

        No step (before the first, or to start over), or one the workflow
        does not have, is the entry step.
        """

        start = step_id if step_id and self.get_step(step_id) is not None else self.entry_step
        reached = self._reachable([start], avoiding="")
        return tuple(step for step in self.steps if step.id in reached)

    def _reachable(self, sources: Collection[str], *, avoiding: str) -> set[str]:
        """The steps reached from ``sources`` (themselves included) without entering ``avoiding``."""

        reached = {source for source in sources if source != avoiding}
        queue = list(reached)
        while queue:
            here = queue.pop()
            for transition in self.transitions:
                nxt = transition.to_step
                if transition.from_step == here and nxt != avoiding and nxt not in reached:
                    reached.add(nxt)
                    queue.append(nxt)
        return reached

    def get_step(self, step_id: str) -> WorkflowStep | None:
        """Return one step by identifier."""

        for step in self.steps:
            if step.id == step_id:
                return step
        return None

    def find_transition(self, step_id: str, outcome: str) -> WorkflowTransition | None:
        """Return the completion transition for one outcome, if present."""

        return self.find_transition_by_trigger(step_id, f"completion:{outcome}")

    def validate(
        self,
        *,
        role_outcomes: Mapping[str, Collection[str]] | None = None,
        branch_roles: Collection[str] | None = None,
        write_scopes: Mapping[str, WriteScope | None] | None = None,
    ladder_room: Mapping[str, int] | None = None,
    ) -> list[str]:
        """Validate the workflow definition and return a list of error messages.

        ``role_outcomes`` maps agent role ids to the outcomes they declare;
        steps using those roles may only transition on declared outcomes.
        ``branch_roles`` are the roles that commit (``run_scope = "branch"``):
        a route that reads what changed must come after one of them.
        ``write_scopes`` maps role ids to their write scope: a freezing step
        is checked against the roles of the steps after it. ``ladder_room``
        maps role ids to the visits their model ladder adds to a step's cap
        (the engine lets a capped step's failed models retry within it): a
        ``visits:`` fact past a cap is reachable within that room.

        Validation checks:
        - builtin role steps support listed outcomes
        - reviewer role transitions include only valid reviewer outcomes
        - terminal _builtin:mark_done has no outgoing transition
        - every non-terminal step has at least one outgoing transition
        - a step and trigger are routed to one default only, and it comes last
        - the facts of a route are facts, and name steps that exist
        - each step only emits outcomes that match its role's contract
        """
        errors: list[str] = []
        step_ids = {step.id for step in self.steps}
        contracts: dict[str, set[str]] = dict(_BUILTIN_OUTCOMES)
        for role_id, outcomes in (role_outcomes or {}).items():
            contracts[role_id] = set(outcomes)

        # Check all transition targets exist
        for transition in self.transitions:
            if transition.from_step not in step_ids:
                errors.append(f"Transition from unknown step {transition.from_step!r}.")
            if transition.to_step not in step_ids:
                errors.append(f"Transition to unknown step {transition.to_step!r}.")

        errors.extend(self._route_errors(step_ids, branch_roles, ladder_room))
        errors.extend(self._freeze_errors(branch_roles, write_scopes))

        # Group transitions by from_step for coverage checks
        outgoing: dict[str, list[WorkflowTransition]] = {}
        for transition in self.transitions:
            outgoing.setdefault(transition.from_step, []).append(transition)

        for step in self.steps:
            if step.role in ("_builtin:mark_done", CLOSE_SPRINT_ROLE):
                if step.id in outgoing and outgoing[step.id]:
                    errors.append(
                        f"Terminal step {step.id!r} ({step.role}) has "
                        f"{len(outgoing[step.id])} outgoing transition(s); it should be terminal."
                    )
                continue

            if step.id not in outgoing or not outgoing[step.id]:
                errors.append(
                    f"Non-terminal step {step.id!r} has no outgoing transitions."
                )
                continue

            # For builtin roles and declared roles, validate outcomes against contract
            if step.role in contracts:
                valid_outcomes = set(contracts[step.role])
                if self.is_sprint_workflow and step.max_visits is not None:
                    # A sprint's step past its cap ends ``capped`` (ADR-0053 decision 1).
                    valid_outcomes.add(CAPPED)
                for transition in outgoing[step.id]:
                    trigger_outcome = transition.trigger.removeprefix("completion:")
                    if trigger_outcome not in valid_outcomes:
                        errors.append(
                            f"Step {step.id!r} (role {step.role!r}) has transition with "
                            f"invalid outcome {trigger_outcome!r}. Expected one of {valid_outcomes}."
                        )
            elif step.role.startswith("_builtin:"):
                # Unknown builtin — allow generic outcomes
                for transition in outgoing[step.id]:
                    trigger_outcome = transition.trigger.removeprefix("completion:")
                    if trigger_outcome not in {
                        "success", "failure", "error", "blocked",
                        "done", "approve", "deny", "steer", "paused",
                        "conflict",
                    }:
                        errors.append(
                            f"Builtin step {step.id!r} has transition with "
                            f"unrecognized outcome {trigger_outcome!r}."
                        )

        errors.extend(self._owner_errors())
        errors.extend(self._creating_errors(outgoing))
        if not errors:
            if self.is_sprint_workflow:
                errors.extend(self._sprint_soundness_errors())
            else:
                errors.extend(self._soundness_errors(contracts))
        return errors

    def _creating_errors(self, outgoing: Mapping[str, list[WorkflowTransition]]) -> list[str]:
        """What a creating step, and a capped step of a sprint, must route (ADR-0053 decisions 1 and 5).

        A creating step routes both its outcomes, ``created`` and ``capped``:
        its cap is part of the workflow, and where the sprint goes at it is
        the workflow's to say. One that makes a fix from a failure names a
        check of the workflow (a command or test step), and is entered only
        from that check's failure: the failure it reads is the one that sent
        the sprint to it. A step of a sprint's workflow with ``max_visits``
        routes ``capped``, the outcome it ends with past its cap.
        """

        errors: list[str] = []
        for step in self.steps:
            routed = {
                transition.trigger.removeprefix("completion:") for transition in outgoing.get(step.id, ())
            }
            if step.role == CREATE_TASKS_ROLE:
                for outcome in ("created", CAPPED):
                    if outcome not in routed:
                        errors.append(
                            f"Step {step.id!r} ({CREATE_TASKS_ROLE}) has no route for its outcome "
                            f"{outcome!r}: a creating step routes both its outcomes, `created` and "
                            "`capped` (its cap reached)."
                        )
                if step.from_failure is not None:
                    check = self.get_step(step.from_failure)
                    if check is None or check.role not in CHECK_ROLES:
                        errors.append(
                            f"Step {step.id!r} makes a fix from the failure of {step.from_failure!r}, "
                            f"which is not a command or test step of this workflow "
                            f"({', '.join(sorted(CHECK_ROLES))})."
                        )
                    else:
                        for transition in self.transitions:
                            if transition.to_step == step.id and (
                                transition.from_step != check.id
                                or transition.trigger != "completion:failure"
                            ):
                                errors.append(
                                    f"Step {step.id!r} makes a fix from the failure of {check.id!r}, "
                                    f"and is entered from {transition.from_step!r} on "
                                    f"{transition.trigger!r}: it is entered only from "
                                    f"{check.id!r}'s failure."
                                )
            elif self.is_sprint_workflow and step.max_visits is not None and CAPPED not in routed:
                errors.append(
                    f"Step {step.id!r} has max_visits = {step.max_visits} in a sprint's workflow and "
                    f"no route for {CAPPED!r}, the outcome it ends with past its cap."
                )
        return errors

    def _owner_errors(self) -> list[str]:
        """What a workflow may contain by whose it is (ADR-0053 decision 1).

        A workflow with a tasks step or a close is a sprint's: every step of
        it is one a sprint's workflow may have (its tasks, a person's or a
        setting's decision, the close); an agent's step is refused there for
        now (not built), and a task's own steps (a merge, marking it done,
        the tests, a command, a route) belong to a task's workflow. A gate's
        policy is the owner's: ``sprint_completion`` in a sprint's workflow,
        the others in a task's.
        """

        errors: list[str] = []
        if self.is_sprint_workflow:
            for step in self.steps:
                if step.role in SPRINT_STEP_ROLES:
                    if step.needs and step.role not in CHECK_ROLES:
                        errors.append(
                            f"Step {step.id!r} ({step.role}) of a sprint's workflow needs resources "
                            f"({', '.join(step.needs)}): only a check step "
                            f"({', '.join(sorted(CHECK_ROLES))}) holds resources in a sprint's workflow."
                        )
                    if step.policy is not None and step.policy not in SPRINT_GATE_POLICIES:
                        errors.append(
                            f"Step {step.id!r} is a gate of a sprint's workflow, and its policy "
                            f"{step.policy!r} is a task's: a sprint's gate takes "
                            f"{' or '.join(SPRINT_GATE_POLICIES)}, or none."
                        )
                    continue
                if not step.role.startswith("_builtin:"):
                    errors.append(
                        f"Step {step.id!r} runs the role {step.role!r}, an agent's step: a workflow "
                        "with a tasks step or a close is a sprint's, and an agent's step in a "
                        "sprint's workflow is not built yet (ADR-0053)."
                    )
                else:
                    errors.append(
                        f"Step {step.id!r} ({step.role}) is a task's step: a workflow with a tasks "
                        "step or a close is a sprint's, and a task's workflow may not contain "
                        f"either ({RUN_TASKS_ROLE}, {CLOSE_SPRINT_ROLE})."
                    )
            return errors
        for step in self.steps:
            if step.role == CREATE_TASKS_ROLE:
                errors.append(
                    f"Step {step.id!r} ({CREATE_TASKS_ROLE}) creates tasks in its owner sprint: "
                    "it belongs to a sprint's workflow (one with a tasks step and a close), "
                    "not a task's."
                )
            if step.policy in SPRINT_GATE_POLICIES:
                errors.append(
                    f"Step {step.id!r} takes the policy {step.policy!r}, a sprint's: a task's "
                    "workflow decides with merge_approval or plan_approval."
                )
        return errors

    def _sprint_soundness_errors(self) -> list[str]:
        """Say why a sprint could not get through this workflow properly.

        A sprint's workflow needs no merge step (its tasks merge in their
        own): it starts at the first step, which may not be the close;
        every step is reached from there; there is a close, and from every
        step a close can be reached.
        """

        errors: list[str] = []
        entry = self.steps[0]
        if entry.role == CLOSE_SPRINT_ROLE:
            errors.append(
                f"A sprint starts at the first step, {entry.id!r}, and that step is the close: "
                "nothing has run yet to close."
            )
        reached = self._reachable([entry.id], avoiding="")
        for step in self.steps:
            if step.id not in reached:
                errors.append(f"Step {step.id!r} is never reached: no step leads to it.")
        closes = [step.id for step in self.steps if step.role == CLOSE_SPRINT_ROLE]
        if not closes:
            errors.append(
                f"No step closes the sprint ({CLOSE_SPRINT_ROLE}), so a sprint would never finish."
            )
        else:
            for step in self.steps:
                if step.id in reached and not any(
                    close in self._reachable([step.id], avoiding="") for close in closes
                ):
                    errors.append(f"From step {step.id!r} a sprint can never reach the close.")
        return errors

    def _route_errors(
        self,
        step_ids: Collection[str],
        branch_roles: Collection[str] | None,
        ladder_room: Mapping[str, int] | None = None,
    ) -> list[str]:
        """What is wrong with how routes share a step and trigger (ADR-0041 section 1).

        Routes from one step and trigger are tried in the file's order and the
        first whose facts all hold is taken, so exactly one has no ``when``
        (the default) and it is the last.
        """

        errors: list[str] = []
        groups: dict[tuple[str, str], list[WorkflowTransition]] = {}
        for transition in self.transitions:
            groups.setdefault((transition.from_step, transition.trigger), []).append(transition)

        for (step, trigger), routes in groups.items():
            defaults = [route for route in routes if not route.when]
            if len(defaults) > 1:
                errors.append(
                    f"Duplicate transition trigger {trigger!r} from {step!r}: "
                    f"{len(defaults)} routes have no facts ({', '.join(repr(r.to_step) for r in defaults)}); "
                    "only the last may be the default."
                )
            elif not defaults:
                errors.append(
                    f"Step {step!r} has routes on {trigger!r} but none without `when`: "
                    "the last route must be the default, for when no facts hold."
                )
            elif routes[-1].when:
                errors.append(
                    f"The default route from {step!r} on {trigger!r} (to {defaults[0].to_step!r}) "
                    "is not last: routes after it would never be tried."
                )

        committing = self._steps_that_commit(branch_roles)
        reached_without_commit = (
            # A step that commits has its own commit by the time its route is chosen.
            self._reached_before_a_commit(committing) - committing
            if branch_roles is not None
            else set()
        )
        loop = self._route_steps_loop()
        if loop:
            errors.append(
                "Routing steps send a task round without anything running in between: "
                f"{' -> '.join(loop)}. A task whose facts hold for none of the other routes "
                "would go round until the visit limit: end the loop at a step that does work."
            )

        after_merge = self._after_a_merge()
        for transition in self.transitions:
            where = f"The route from {transition.from_step!r} to {transition.to_step!r} on {transition.trigger!r}"
            if not isinstance(transition.when, tuple) or any(not isinstance(f, str) for f in transition.when):
                errors.append(f"{where}: `when` must be a list of facts.")
                continue
            for text in transition.when:
                try:
                    fact = parse_fact(text)
                except FactError as exc:
                    errors.append(f"{where}: {exc}")
                    continue
                if fact.kind == VISITS and fact.names[0] not in step_ids:
                    errors.append(f"{where} tests visits to unknown step {fact.names[0]!r}.")
                elif fact.kind == VISITS and not fact.negated:
                    capped = self.get_step(fact.names[0])
                    cap = capped.max_visits
                    room = (ladder_room or {}).get(capped.role, 0)
                    if cap is not None and fact.count > cap + room:
                        errors.append(
                            f"{where} tests {text!r}, but step {fact.names[0]!r} has max_visits = {cap}"
                            + (f" (and {room} more for its role's models)" if room else "")
                            + ": "
                            "the cap blocks the task before it can enter the step a "
                            f"{fact.count}th time, so the route can never be taken."
                        )
                if fact.kind in CHANGE_FACTS and transition.from_step in reached_without_commit:
                    errors.append(
                        f"{where} tests {text!r} from step {transition.from_step!r}, which a task can "
                        "reach before any step that commits (a role with run_scope = \"branch\"): "
                        "nothing has changed yet there."
                    )
                if fact.kind in CHANGE_FACTS and (transition.from_step, transition.trigger) in after_merge:
                    errors.append(
                        f"{where} tests {text!r} after the merge step: the branch is then on the "
                        "default branch, so nothing reads as changed and the fact never holds."
                    )
        return errors

    def _freeze_errors(
        self,
        branch_roles: Collection[str] | None,
        write_scopes: Mapping[str, WriteScope | None] | None,
    ) -> list[str]:
        """What is wrong with the steps that freeze (ADR-0041 section 3).

        A freezing step is an agent step that commits. A step after it whose
        role may change what the freezing role may (its write scope is ``all``
        or overlaps; a role that declares none is not checked, so it counts
        as ``all``) needs a route on ``frozen_touched``, or a change to a
        frozen file would go on to the merge with nothing deciding what to do.
        """

        errors: list[str] = []
        freezing = [step for step in self.steps if step.freeze]
        for step in freezing:
            if step.role.startswith("_builtin:"):
                errors.append(
                    f"Step {step.id!r} sets `freeze`, but its role {step.role!r} is not an agent: "
                    "only a step whose role commits can freeze what it committed."
                )
            elif branch_roles is not None and step.role not in set(branch_roles):
                errors.append(
                    f"Step {step.id!r} sets `freeze`, but its role {step.role!r} does not commit "
                    "(run_scope = \"branch\" and a tool that changes a file): nothing would be frozen."
                )
        errors.extend(self._frozen_route_errors(freezing))
        if write_scopes is None:
            return errors
        committing = set(branch_roles) if branch_roles is not None else None
        routed = {
            transition.from_step
            for transition in self.transitions
            if any(_is_frozen_touched(text) for text in transition.when)
        }
        for freezer in freezing:
            if freezer.role.startswith("_builtin:"):
                continue
            frozen_scope = write_scopes.get(freezer.role)
            unrouted: list[str] = []
            for later in self._steps_after(freezer.id, restart=True):
                if later.id in routed or later.id == freezer.id:
                    continue
                if later.role.startswith("_builtin:") or later.role not in write_scopes:
                    continue
                if committing is not None and later.role not in committing:
                    continue
                if scopes_may_overlap(write_scopes[later.role], frozen_scope):
                    unrouted.append(later.id)
            if unrouted:
                names = ", ".join(repr(step) for step in unrouted)
                scope = "any file" if frozen_scope in (None, "all") else write_scope_text(frozen_scope)
                errors.append(
                    f"Step {freezer.id!r} freezes what it commits ({scope}), and the later step(s) "
                    f"{names} have a role whose write scope can cover it, but the workflow has no "
                    f"route with `when = [\"frozen_touched\"]` from {'it' if len(unrouted) == 1 else 'them'}: "
                    "a change to a frozen file would reach the merge with nothing deciding. Add a "
                    "route on frozen_touched from each, to send the task back or to a question "
                    "(`ask`), or narrow the role's write_scope."
                )
        return errors

    def _frozen_route_errors(self, freezing: list[WorkflowStep]) -> list[str]:
        """What is wrong with the routes on ``frozen_touched`` (FOR-115 review).

        The fact is only true after a freeze, so a route on it needs a step
        that freezes and can come before its step. A route on it must not go
        straight to the merge or past it: a person or an earlier step is to
        decide what to do with the change, not the merge's refusal.
        """

        errors: list[str] = []
        merges = {step.id for step in self.steps if step.role == "_builtin:merge"}
        # The merge, and what follows it once it lands (not the steps it sends work back to).
        past_merge = set(merges)
        landed = list(merges)
        while landed:
            here = landed.pop()
            for transition in self.transitions:
                if (
                    transition.from_step == here
                    and transition.trigger == "completion:success"
                    and transition.to_step not in past_merge
                ):
                    past_merge.add(transition.to_step)
                    landed.append(transition.to_step)
        before_freeze = {
            step.id for freezer in freezing for step in self._steps_after(freezer.id, restart=True)
        } | {freezer.id for freezer in freezing}
        for transition in self.transitions:
            if not any(_is_frozen_touched(text) for text in transition.when):
                continue
            where = f"The route from {transition.from_step!r} to {transition.to_step!r} on `frozen_touched`"
            if transition.from_step not in before_freeze:
                errors.append(
                    f"{where} has no freezing step before it: no step sets `freeze = true` "
                    f"that {transition.from_step!r} can come after, so the fact is never true there."
                )
            target = self.get_step(transition.to_step)
            if target is None or target.role == "_builtin:human_gate":
                continue
            if transition.to_step in past_merge:
                errors.append(
                    f"{where} leads to the merge or a step after it ({transition.to_step!r}) "
                    "without a human gate: a change to a frozen file must go back to a step or "
                    "to a person, not on to the merge."
                )
            elif self._reaches_merge_unattended(transition.to_step, merges):
                errors.append(
                    f"{where} leads to {transition.to_step!r}, from which the merge is reached "
                    "through built-in steps alone, with no agent step or human gate on the way: "
                    "a change to a frozen file must go back to a step or to a person, not on to the merge."
                )
        return errors

    def _reaches_merge_unattended(self, start: str, merges: set[str]) -> bool:
        """Whether walking forward from ``start`` through built-in steps reaches the merge.

        A human gate or an agent step ends a walk: a person or an agent decides there.
        """

        seen: set[str] = set()
        queue = [start]
        while queue:
            here = queue.pop()
            if here in seen:
                continue
            seen.add(here)
            if here in merges:
                return True
            step = self.get_step(here)
            if step is None or step.role == "_builtin:human_gate" or not step.role.startswith("_builtin:"):
                continue
            queue.extend(t.to_step for t in self.transitions if t.from_step == here)
        return False

    def _steps_after(self, step_id: str, *, restart: bool = False) -> list[WorkflowStep]:
        """The steps a task can reach from ``step_id``, in the file's order (not itself).

        With ``restart`` the steps reachable from the entry step count too, and
        the step itself when a restart reaches it: every unblock starts the
        workflow over at the first step, so a step before ``step_id`` can run
        after it.
        """

        reached: set[str] = set()
        queue = [step_id]
        if restart:
            reached.add(self.entry_step)
            queue.append(self.entry_step)
        while queue:
            here = queue.pop()
            for transition in self.transitions:
                if transition.from_step == here and transition.to_step not in reached:
                    reached.add(transition.to_step)
                    queue.append(transition.to_step)
        return [
            step for step in self.steps if step.id in reached and (restart or step.id != step_id)
        ]

    def _route_steps_loop(self) -> list[str]:
        """A cycle made only of ``_builtin:route`` steps, as a path, or [] when there is none."""

        routing = {step.id for step in self.steps if step.role == "_builtin:route"}
        edges: dict[str, list[str]] = {}
        for transition in self.transitions:
            if transition.from_step in routing and transition.to_step in routing:
                edges.setdefault(transition.from_step, []).append(transition.to_step)
        state: dict[str, int] = {}
        stack: list[str] = []

        def visit(step: str) -> list[str]:
            state[step] = 1
            stack.append(step)
            for nxt in edges.get(step, []):
                if state.get(nxt) == 1:
                    return stack[stack.index(nxt):] + [nxt]
                if nxt not in state:
                    found = visit(nxt)
                    if found:
                        return found
            stack.pop()
            state[step] = 2
            return []

        for step in sorted(routing):
            if step not in state:
                found = visit(step)
                if found:
                    return found
        return []

    def _after_a_merge(self) -> set[tuple[str, str]]:
        """The (step, trigger) pairs a task can only meet once its branch is merged.

        A merge step's success, and every step reached from it: there the
        branch is an ancestor of the default branch, and its change is empty.
        """

        merges = {step.id for step in self.steps if step.role == "_builtin:merge"}
        reached: set[str] = set()
        queue = [
            t.to_step for t in self.transitions
            if t.from_step in merges and t.trigger == "completion:success"
        ]
        while queue:
            step = queue.pop()
            if step in reached or step in merges:
                continue
            reached.add(step)
            queue.extend(t.to_step for t in self.transitions if t.from_step == step)
        return {
            (t.from_step, t.trigger)
            for t in self.transitions
            if t.from_step in reached
            or (t.from_step in merges and t.trigger == "completion:success")
        }

    def _steps_that_commit(self, branch_roles: Collection[str] | None) -> set[str]:
        wanted = set(branch_roles or ())
        return {step.id for step in self.steps if step.role in wanted}

    def _reached_before_a_commit(self, committing: Collection[str]) -> set[str]:
        """Steps a task can reach from the first without passing a step that commits.

        A step that commits is in the set when it can be reached that way, but
        what follows it is not: by then its commit exists.
        """

        reached = {self.entry_step}
        queue = [self.entry_step]
        while queue:
            here = queue.pop(0)
            if here in committing:
                continue
            for transition in self.transitions:
                if transition.from_step == here and transition.to_step not in reached:
                    reached.add(transition.to_step)
                    queue.append(transition.to_step)
        return reached

    def _soundness_errors(self, contracts: Mapping[str, Collection[str]]) -> list[str]:
        """Say why a task could not get through this workflow properly.

        The checks above are about each route; these are about the whole:

        - a task starts at the first step, which must be one that can start;
        - every step is reached from there, and from every step the end
          (a ``_builtin:mark_done`` step) can be reached;
        - in a workflow that has a merge step (a ``_builtin:merge`` step,
          told by its role), the end is only reached through a successful
          merge, so nothing is marked done with its work unmerged;
        - and a merge is only reached with the tests having passed since
          the last step that may have changed the code.

        A workflow without a merge step is sound when the first three hold
        (ADR-0053 decision 4): its tasks end without a merge.
        """

        MERGE, DONE, TESTS = "_builtin:merge", "_builtin:mark_done", "_builtin:run_tests"
        role_of = {step.id: step.role for step in self.steps}
        entry = self.entry_step
        edges = [
            (t.from_step, t.trigger.removeprefix("completion:"), t.to_step) for t in self.transitions
        ]

        def reach(sources: Collection[str], skip=lambda edge: False) -> dict[str, str | None]:
            """Steps reachable from ``sources``, each with the step it was reached from."""

            came_from: dict[str, str | None] = {source: None for source in sources}
            queue = list(sources)
            while queue:
                here = queue.pop(0)
                for edge in edges:
                    if edge[0] == here and not skip(edge) and edge[2] not in came_from:
                        came_from[edge[2]] = here
                        queue.append(edge[2])
            return came_from

        def path(came_from: Mapping[str, str | None], step: str) -> str:
            steps = [step]
            while came_from[steps[0]] is not None:
                steps.insert(0, str(came_from[steps[0]]))
            return " -> ".join(steps)

        errors: list[str] = []
        if role_of[entry] in (MERGE, DONE):
            errors.append(
                f"A task starts at the first step, {entry!r}, and that step is "
                f"{'the merge' if role_of[entry] == MERGE else 'the one that marks it done'}: "
                "there is nothing yet to merge or finish."
            )

        reached = reach([entry])
        for step in self.steps:
            if step.id not in reached:
                errors.append(f"Step {step.id!r} is never reached: no step leads to it.")

        ends = [step.id for step in self.steps if step.role == DONE]
        if not ends:
            errors.append("No step marks the task done, so a task would never finish.")
        else:
            for step in self.steps:
                if step.id in reached and not any(end in reach([step.id]) for end in ends):
                    errors.append(f"From step {step.id!r} a task can never reach the end.")

        if not self.has_merge_step:
            # Rules 4 and 5 are about the merge: a task of this workflow ends without one.
            return list(dict.fromkeys(errors))

        unmerged = reach([entry], skip=lambda edge: role_of[edge[0]] == MERGE and edge[1] == "success")
        for end in ends:
            if end in unmerged and role_of[entry] != DONE:
                errors.append(
                    f"A task can reach {end!r} without a successful merge ({path(unmerged, end)}): "
                    "its work would be marked done and never merged."
                )

        # A step may have changed the code if an agent does it and it does not
        # end in a decision. Only roles whose endings are known are counted.
        changers = [
            step.id
            for step in self.steps
            if not step.role.startswith("_builtin:")
            and step.role in contracts
            and "approve" not in contracts[step.role]
        ]
        for source in dict.fromkeys([entry, *changers]):
            if source not in reached:
                continue
            untested = reach([source], skip=lambda edge: role_of[edge[0]] == TESTS and edge[1] == "success")
            for step in self.steps:
                if step.role == MERGE and step.id in untested and step.id != source:
                    errors.append(
                        f"A task can reach the merge step {step.id!r} from {source!r} without the tests "
                        f"passing in between ({path(untested, step.id)})."
                    )
        return list(dict.fromkeys(errors))

    def find_transition_by_trigger(
        self,
        step_id: str,
        trigger: str,
    ) -> WorkflowTransition | None:
        """Return the transition matching one step and trigger, if present.

        Where routes depend on facts, this is the first of them; the engine
        chooses among them (``routes_from``).
        """

        routes = self.routes_from(step_id, trigger)
        return routes[0] if routes else None

    def routes_from(self, step_id: str, trigger: str) -> tuple[WorkflowTransition, ...]:
        """Every route from one step on one trigger, in the file's order."""

        return tuple(
            transition
            for transition in self.transitions
            if transition.from_step == step_id and transition.trigger == trigger
        )

    def route_project_errors(
        self, *, labels: Mapping[str, str], path_groups: Mapping[str, object]
    ) -> list[str]:
        """The labels and path groups the routes name that a project does not."""

        return project_route_errors(
            (
                (f"The route from {t.from_step!r} to {t.to_step!r} on {t.trigger!r}", t.when)
                for t in self.transitions
                if t.when
            ),
            labels=labels,
            path_groups=path_groups,
        )


def _is_frozen_touched(text: object) -> bool:
    """Whether a fact says ``frozen_touched``, not negated (``not:`` is the other way round)."""

    try:
        fact = parse_fact(text)
    except FactError:
        return False
    return fact.kind == FROZEN_TOUCHED and not fact.negated


GATE_POLICIES: tuple[str, ...] = ("merge_approval", "plan_approval", "sprint_completion")
#: The policies of a sprint's gate: the project setting that answers it in a person's place.
SPRINT_GATE_POLICIES: tuple[str, ...] = ("sprint_completion",)


def _optional_policy(step_data: Mapping[str, Any], workflow_path: Path) -> str | None:
    value = step_data.get("policy")
    if value is None:
        return None
    if not isinstance(value, str) or value not in GATE_POLICIES:
        raise WorkflowLoadError(
            f"{workflow_path}: step policy must be one of {', '.join(GATE_POLICIES)}, got {value!r}."
        )
    if step_data.get("role") != "_builtin:human_gate":
        raise WorkflowLoadError(
            f"{workflow_path}: only _builtin:human_gate steps may declare a policy."
        )
    return value


def _optional_max_visits(step_data: Mapping[str, Any], workflow_path: Path) -> int | None:
    value = step_data.get("max_visits")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise WorkflowLoadError(
            f"{workflow_path}: step {step_data.get('id')!r}: max_visits must be a "
            f"positive integer, got {value!r}."
        )
    if step_data.get("role") == "_builtin:human_gate":
        # A gate already waits for a person; a cap on it would block the task
        # as a gate block, which unblocking refuses and approving skips.
        raise WorkflowLoadError(
            f"{workflow_path}: step {step_data.get('id')!r}: a human gate takes no "
            "max_visits; cap the step that sends the task back to it instead."
        )
    return value


def _optional_freeze(step_data: Mapping[str, Any], workflow_path: Path) -> bool:
    value = step_data.get("freeze", False)
    if not isinstance(value, bool):
        raise WorkflowLoadError(
            f"{workflow_path}: step {step_data.get('id')!r}: freeze must be true or false, "
            f"got {value!r}."
        )
    return value


def _optional_command(step_data: Mapping[str, Any], workflow_path: Path) -> str | None:
    """A command step's ``command``: one line, required there and refused anywhere else."""

    value = step_data.get("command")
    step_id = step_data.get("id")
    field = f"steps.{step_id}.command" if isinstance(step_id, str) and step_id else None
    where = f"{workflow_path}: step {step_id!r}"
    if step_data.get("role") != COMMAND_ROLE:
        if value is not None:
            raise WorkflowLoadError(
                f"{where}: only a {COMMAND_ROLE} step names a command; the tests' is the "
                "project's `test_command`.",
                field=field,
            )
        return None
    if not isinstance(value, str) or not value.strip():
        raise WorkflowLoadError(
            f"{where}: a {COMMAND_ROLE} step names the command it runs "
            '(`command = "..."`); this one names none.',
            field=field,
        )
    if "\n" in value.strip() or "\r" in value.strip():
        raise WorkflowLoadError(
            f"{where}: command is one line; put a longer one in a script.",
            field=field,
        )
    return value.strip()


def _optional_timeout_seconds(step_data: Mapping[str, Any], workflow_path: Path) -> int | None:
    """A command step's ``timeout_seconds``: a whole number of seconds, 0 for no limit."""

    value = step_data.get("timeout_seconds")
    if value is None:
        return None
    step_id = step_data.get("id")
    field = f"steps.{step_id}.timeout_seconds" if isinstance(step_id, str) and step_id else None
    where = f"{workflow_path}: step {step_id!r}"
    if step_data.get("role") != COMMAND_ROLE:
        raise WorkflowLoadError(
            f"{where}: only a {COMMAND_ROLE} step names a timeout_seconds; the tests' is the "
            "project's `test_timeout_seconds`, an agent's its role's.",
            field=field,
        )
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WorkflowLoadError(
            f"{where}: timeout_seconds is a whole number of seconds, 0 for no limit, got {value!r}.",
            field=field,
        )
    return value


def _optional_max_tasks(step_data: Mapping[str, Any], workflow_path: Path) -> int | None:
    """A creating step's ``max_tasks``: a positive whole number, required there, refused elsewhere."""

    value = step_data.get("max_tasks")
    where = f"{workflow_path}: step {step_data.get('id')!r}"
    if step_data.get("role") != CREATE_TASKS_ROLE:
        if value is not None:
            raise WorkflowLoadError(f"{where}: only a {CREATE_TASKS_ROLE} step names a max_tasks.")
        return None
    if value is None:
        raise WorkflowLoadError(
            f"{where}: a {CREATE_TASKS_ROLE} step has a cap on the tasks it creates in one "
            "sprint (`max_tasks = <n>`); this one has none (ADR-0053 decision 5)."
        )
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise WorkflowLoadError(f"{where}: max_tasks is a positive whole number, got {value!r}.")
    return value


#: The fields of a task a creating step declares, as the TOML names them.
_TEMPLATE_FIELDS = ("title", "type", "description", "criteria", "labels", "workflow")


def _optional_templates(step_data: Mapping[str, Any], workflow_path: Path) -> tuple[TaskTemplate, ...]:
    """A creating step's ``[[steps.tasks]]``: the tasks it creates, each with a title and a type."""

    value = step_data.get("tasks")
    where = f"{workflow_path}: step {step_data.get('id')!r}"
    if value is None:
        return ()
    if step_data.get("role") != CREATE_TASKS_ROLE:
        raise WorkflowLoadError(f"{where}: only a {CREATE_TASKS_ROLE} step declares tasks.")
    if not isinstance(value, list) or not value or not all(isinstance(item, dict) for item in value):
        raise WorkflowLoadError(f"{where}: tasks is a list of tables (`[[steps.tasks]]`), one per task.")
    from ..domain.models import TASK_TYPES

    templates: list[TaskTemplate] = []
    for number, item in enumerate(value, start=1):
        here = f"{where}: task {number}"
        unknown = sorted(set(item) - set(_TEMPLATE_FIELDS))
        if unknown:
            raise WorkflowLoadError(
                f"{here}: {', '.join(unknown)} is not a field of a task; a task has "
                f"{', '.join(_TEMPLATE_FIELDS)}."
            )
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise WorkflowLoadError(f"{here}: a task has a title.")
        task_type = item.get("type", "feature")
        if task_type not in TASK_TYPES:
            raise WorkflowLoadError(f"{here}: type is one of {', '.join(TASK_TYPES)}, got {task_type!r}.")
        texts: dict[str, str | None] = {}
        for name in ("description", "criteria", "workflow"):
            text = item.get(name)
            if text is not None and not isinstance(text, str):
                raise WorkflowLoadError(f"{here}: {name} is text, got {text!r}.")
            texts[name] = text.strip() if isinstance(text, str) and text.strip() else None
        labels = item.get("labels", [])
        if not isinstance(labels, list) or not all(isinstance(label, str) and label.strip() for label in labels):
            raise WorkflowLoadError(f"{here}: labels is a list of labels' names, got {labels!r}.")
        templates.append(
            TaskTemplate(
                title=title.strip(),
                task_type=task_type,
                description=texts["description"],
                criteria=texts["criteria"],
                labels=tuple(label.strip() for label in labels),
                workflow=texts["workflow"],
            )
        )
    return tuple(templates)


def _optional_from_failure(step_data: Mapping[str, Any], workflow_path: Path) -> str | None:
    """A creating step's ``from_failure``: the step whose recorded failure it makes a fix task from."""

    value = step_data.get("from_failure")
    where = f"{workflow_path}: step {step_data.get('id')!r}"
    if step_data.get("role") != CREATE_TASKS_ROLE:
        if value is not None:
            raise WorkflowLoadError(f"{where}: only a {CREATE_TASKS_ROLE} step names a from_failure.")
        return None
    has_tasks = step_data.get("tasks") is not None
    if value is None:
        if not has_tasks:
            raise WorkflowLoadError(
                f"{where}: a {CREATE_TASKS_ROLE} step declares the tasks it creates "
                "(`[[steps.tasks]]`) or names the check whose failure it files a fix for "
                '(`from_failure = "<step>"`); this one does neither.'
            )
        return None
    if has_tasks:
        raise WorkflowLoadError(
            f"{where}: a {CREATE_TASKS_ROLE} step creates its declared tasks or a fix from "
            "a failure, not both."
        )
    if not isinstance(value, str) or not value.strip():
        raise WorkflowLoadError(f"{where}: from_failure names a step, got {value!r}.")
    return value.strip()


def _optional_needs(step_data: Mapping[str, Any], workflow_path: Path) -> tuple[str, ...]:
    """A step's ``needs``: a list of resources' names, each once."""

    value = step_data.get("needs")
    if value is None:
        return ()
    where = f"{workflow_path}: step {step_data.get('id')!r}"
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise WorkflowLoadError(f"{where}: needs is a list of resources' names, got {value!r}.")
    if step_data.get("role") == "_builtin:human_gate":
        raise WorkflowLoadError(
            f"{where}: a human gate waits for a person and holds nothing; it takes no needs."
        )
    names: list[str] = []
    for item in value:
        try:
            name = clean_resource_name(item)
        except ResourceError as exc:
            raise WorkflowLoadError(f"{where}: needs: {exc}") from exc
        if name in names:
            raise WorkflowLoadError(f"{where}: needs names {name!r} twice.")
        names.append(name)
    return tuple(names)


def _optional_requires(
    step_data: Mapping[str, Any], workflow_path: Path
) -> tuple[MergeRequirement, ...] | None:
    """A merge step's ``requires``: named requirements from ``domain/merge_requirements.py``.

    Returns ``None`` when omitted (for non-merge steps, or for a stored
    workflow's merge step whose list is filled by :func:`legacy_merge_requirements`
    on load). A list without ``tests_passed``, an empty one included, is
    read as written: :func:`parse_workflow` refuses it.
    """

    if "requires" not in step_data or step_data.get("requires") is None:
        return None
    where = f"{workflow_path}: step {step_data.get('id')!r}"
    if step_data.get("role") != MERGE_ROLE:
        raise WorkflowLoadError(f"{where}: only a {MERGE_ROLE} step declares `requires`.")
    value = step_data["requires"]
    if not isinstance(value, list):
        raise WorkflowLoadError(
            f"{where}: requires must be a list of requirement names, got {value!r}."
        )
    reqs: list[MergeRequirement] = []
    seen: set[str] = set()
    for item in value:
        try:
            req = parse_requirement(item)
        except MergeRequirementError as exc:
            raise WorkflowLoadError(f"{where}: requires: {exc}.") from exc
        if req.name in seen:
            raise WorkflowLoadError(f"{where}: requires names {req.name!r} twice.")
        seen.add(req.name)
        reqs.append(req)
    return tuple(reqs)


def default_workflows_dir() -> Path:
    """Return the shipped workflows directory."""

    return WORKFLOWS_DIR


def load_workflow(
    path: str | Path,
    *,
    available_role_ids: Collection[str] | None = None,
    role_outcomes: Mapping[str, Collection[str]] | None = None,
    branch_roles: Collection[str] | None = None,
    write_scopes: Mapping[str, WriteScope | None] | None = None,
    ladder_room: Mapping[str, int] | None = None,
    roles: Mapping[str, RoleDefinition] | None = None,
) -> WorkflowDefinition:
    """Load one workflow definition from disk."""

    workflow_path = Path(path)
    return parse_workflow(
        tomllib.loads(definition_text(workflow_path)),
        workflow_path,
        available_role_ids=available_role_ids,
        role_outcomes=role_outcomes,
        branch_roles=branch_roles,
        write_scopes=write_scopes,
        ladder_room=ladder_room,
        roles=roles,
    )


def load_workflow_text(
    text: str,
    source: str | Path,
    *,
    available_role_ids: Collection[str] | None = None,
    role_outcomes: Mapping[str, Collection[str]] | None = None,
    branch_roles: Collection[str] | None = None,
    write_scopes: Mapping[str, WriteScope | None] | None = None,
    ladder_room: Mapping[str, int] | None = None,
    roles: Mapping[str, RoleDefinition] | None = None,
    kept: bool = False,
) -> WorkflowDefinition:
    """Load one workflow definition from TOML text; ``source`` names it in errors.

    ``kept`` is for text already in the database, as :func:`parse_workflow` says.
    """

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise WorkflowLoadError(f"{source}: not valid TOML: {exc}") from exc
    return parse_workflow(
        data,
        Path(source),
        available_role_ids=available_role_ids,
        role_outcomes=role_outcomes,
        branch_roles=branch_roles,
        write_scopes=write_scopes,
        ladder_room=ladder_room,
        roles=roles,
        kept=kept,
    )


def parse_workflow(
    data: Mapping[str, Any],
    workflow_path: Path,
    *,
    available_role_ids: Collection[str] | None = None,
    role_outcomes: Mapping[str, Collection[str]] | None = None,
    branch_roles: Collection[str] | None = None,
    write_scopes: Mapping[str, WriteScope | None] | None = None,
    ladder_room: Mapping[str, int] | None = None,
    roles: Mapping[str, RoleDefinition] | None = None,
    kept: bool = False,
) -> WorkflowDefinition:
    """Build one workflow definition from decoded TOML.

    A merge step whose ``requires`` leaves out the tests, or asks for an
    approval no gate gives, is refused. With
    ``kept`` (text a project or a task's instance keeps, which may have been
    saved before that was refused) it loads: the project's other work and the
    tasks already started with it go on, no task starts with it
    (``definitions/workflow_choice.py``), and the merge guard refuses its
    merges.
    """

    try:
        workflow_data = _require_mapping(data, "workflow", workflow_path)
    except KeyError as exc:
        raise WorkflowLoadError(
            f"{workflow_path}: missing required section {exc.args[0]!r}."
        ) from exc

    steps_data = _require_table_array(data.get("steps"), "steps", workflow_path)
    transitions_data = _require_table_array(
        data.get("transitions"),
        "transitions",
        workflow_path,
        default=(),
    )
    gates_data = _require_table_array(data.get("gates"), "gates", workflow_path, default=())

    steps = tuple(
        WorkflowStep(
            id=_require_string(step_data, "id", workflow_path),
            role=_require_string(step_data, "role", workflow_path),
            policy=_optional_policy(step_data, workflow_path),
            max_visits=_optional_max_visits(step_data, workflow_path),
            freeze=_optional_freeze(step_data, workflow_path),
            needs=_optional_needs(step_data, workflow_path),
            command=_optional_command(step_data, workflow_path),
            timeout_seconds=_optional_timeout_seconds(step_data, workflow_path),
            max_tasks=_optional_max_tasks(step_data, workflow_path),
            tasks=_optional_templates(step_data, workflow_path),
            from_failure=_optional_from_failure(step_data, workflow_path),
            requires=_optional_requires(step_data, workflow_path),
        )
        for step_data in steps_data
    )
    if not steps:
        raise WorkflowLoadError(f"{workflow_path}: workflow must declare at least one step.")

    step_ids = [step.id for step in steps]
    duplicate_step_ids = _duplicates(step_ids)
    if duplicate_step_ids:
        raise WorkflowLoadError(
            f"{workflow_path}: duplicate step ids: {', '.join(sorted(duplicate_step_ids))}."
        )

    known_roles = set(available_role_ids or ())
    if available_role_ids is not None:
        for step in steps:
            if step.role.startswith("_builtin:"):
                continue
            if step.role not in known_roles:
                raise WorkflowLoadError(
                    f"{workflow_path}: step {step.id!r} references unknown role {step.role!r}."
                )

    transitions = tuple(
        WorkflowTransition(
            from_step=_require_string(transition_data, "from", workflow_path),
            trigger=_require_string(transition_data, "trigger", workflow_path),
            to_step=_require_string(transition_data, "to", workflow_path),
            carry_output=_require_bool(
                transition_data,
                "carry_output",
                workflow_path,
                default=False,
            ),
            when=_optional_facts(transition_data, workflow_path),
        )
        for transition_data in transitions_data
    )
    valid_step_ids = set(step_ids)
    for transition in transitions:
        if transition.from_step not in valid_step_ids:
            raise WorkflowLoadError(
                f"{workflow_path}: transition from unknown step {transition.from_step!r}."
            )
        if transition.to_step not in valid_step_ids:
            raise WorkflowLoadError(
                f"{workflow_path}: transition to unknown step {transition.to_step!r}."
            )

    gates = tuple(
        WorkflowGate(
            trigger=_require_string(gate_data, "trigger", workflow_path),
            action=_require_string(gate_data, "action", workflow_path),
            message=_require_string(gate_data, "message", workflow_path),
        )
        for gate_data in gates_data
    )
    duplicate_gate_triggers = _duplicates([gate.trigger for gate in gates])
    if duplicate_gate_triggers:
        raise WorkflowLoadError(
            f"{workflow_path}: duplicate gate triggers: {', '.join(sorted(duplicate_gate_triggers))}."
        )

    fallback_data = data.get("fallback")
    fallback = None
    if fallback_data is not None:
        if not isinstance(fallback_data, dict):
            raise WorkflowLoadError(f"{workflow_path}: expected 'fallback' to be a table.")
        fallback = WorkflowFallback(
            action=_require_string(fallback_data, "action", workflow_path),
            message=_require_string(fallback_data, "message", workflow_path),
        )

    definition = WorkflowDefinition(
        id=_require_string(workflow_data, "id", workflow_path),
        name=_require_string(workflow_data, "name", workflow_path),
        methodology=_require_string(workflow_data, "methodology", workflow_path),
        steps=steps,
        transitions=transitions,
        gates=gates,
        fallback=fallback,
        source_path=workflow_path,
    )

    # A stored workflow whose merge step omits ``requires`` gets the list the
    # old guard rules would have applied to it (the one place they remain).
    resolved_roles = (
        roles
        if roles is not None
        else (
            available_role_ids
            if isinstance(available_role_ids, Mapping)
            and all(isinstance(v, RoleDefinition) for v in available_role_ids.values())
            else None
        )
    )
    if any(step.role == MERGE_ROLE and step.requires is None for step in definition.steps):
        default_requires = legacy_merge_requirements(
            definition, resolved_roles if resolved_roles is not None else {}
        )
        for step in definition.steps:
            if step.role == MERGE_ROLE and step.requires is None:
                step.requires = default_requires

    refused = definition.merge_requires_errors()
    if refused and not kept:
        raise WorkflowLoadError(f"{workflow_path}: {' '.join(refused)}")

    validation_errors = definition.validate(
        role_outcomes=role_outcomes, branch_roles=branch_roles, write_scopes=write_scopes,
        ladder_room=ladder_room,
    )
    if validation_errors:
        raise WorkflowLoadError(
            f"{workflow_path}: validation errors: {'; '.join(validation_errors)}"
        )

    return definition


def load_workflows(
    directory: str | Path | None = None,
    *,
    available_role_ids: Collection[str] | None = None,
    role_outcomes: Mapping[str, Collection[str]] | None = None,
    branch_roles: Collection[str] | None = None,
    write_scopes: Mapping[str, WriteScope | None] | None = None,
    ladder_room: Mapping[str, int] | None = None,
    roles: Mapping[str, RoleDefinition] | None = None,
) -> dict[str, WorkflowDefinition]:
    """Load all workflow definitions from one directory."""

    workflows_dir = default_workflows_dir() if directory is None else Path(directory)
    if not workflows_dir.is_dir():
        raise WorkflowLoadError(f"{workflows_dir}: workflows directory does not exist.")

    workflows: dict[str, WorkflowDefinition] = {}
    for path in definition_files(workflows_dir):
        workflow = load_workflow(
            path,
            available_role_ids=available_role_ids,
            role_outcomes=role_outcomes,
            branch_roles=branch_roles,
            write_scopes=write_scopes,
            ladder_room=ladder_room,
            roles=roles,
        )
        if workflow.id in workflows:
            raise WorkflowLoadError(
                f"{path}: duplicate workflow id {workflow.id!r}; already defined in {workflows[workflow.id].source_path}."
            )
        workflows[workflow.id] = workflow
    return workflows


def text_has_merge_step(text: str) -> bool:
    """Whether a workflow's pinned text (:func:`workflow_text`) has a merge step, told by its role.

    Read without the roles, for a reader that has only the instance's text
    (how a done task finished). Text that does not parse is said to have
    one: the careful answer, under which a task is never read as having
    ended without a merge it should have had.
    """

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return True
    steps = data.get("steps")
    if not isinstance(steps, list):
        return True
    return any(isinstance(step, dict) and step.get("role") == MERGE_ROLE for step in steps)


def text_conditional_routes(text: str) -> list[dict[str, Any]]:
    """The routes with a ``when`` in a workflow's pinned text: ``{from, trigger, to, when}``, in its order.

    Read without the roles, for a reader that has only the instance's text
    (a task's timeline). Text that does not parse names none.
    """

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []
    routes = data.get("transitions")
    return [
        {"from": route.get("from"), "trigger": route.get("trigger"), "to": route.get("to"), "when": list(route["when"])}
        for route in (routes if isinstance(routes, list) else [])
        if isinstance(route, dict) and isinstance(route.get("when"), list) and route["when"]
    ]


def workflow_text(workflow: WorkflowDefinition) -> str:
    """The TOML text of a workflow as it was resolved: written from the definition.

    What a task's instance pins (ADR-0053 decision 1), and what its digest
    is of. Written from the definition, not copied from the file it came
    from, so that the same definition has the same text and digest wherever
    it is kept, and a definition built or changed in code has its own. It
    loads back to the same definition; comments and layout are not kept.
    Every field of the definition is written (``tests/test_task_workflow.py``
    checks it): a field added to a step, a route or the workflow is added here.
    """

    def value(item: object) -> str:
        if isinstance(item, bool):
            return "true" if item else "false"
        if isinstance(item, int):
            return str(item)
        if isinstance(item, (tuple, list)):
            return "[" + ", ".join(value(each) for each in item) + "]"
        # A JSON string is a TOML basic string: the same escapes.
        return json.dumps(str(item), ensure_ascii=False)

    def table(header: str, pairs: list[tuple[str, object]]) -> list[str]:
        return [header, *(f"{key} = {value(item)}" for key, item in pairs), ""]

    lines = table(
        "[workflow]",
        [("id", workflow.id), ("name", workflow.name), ("methodology", workflow.methodology)],
    )
    for step in workflow.steps:
        pairs: list[tuple[str, object]] = [("id", step.id), ("role", step.role)]
        if step.policy is not None:
            pairs.append(("policy", step.policy))
        if step.max_visits is not None:
            pairs.append(("max_visits", step.max_visits))
        if step.freeze:
            pairs.append(("freeze", True))
        if step.needs:
            pairs.append(("needs", step.needs))
        if step.command is not None:
            pairs.append(("command", step.command))
        if step.timeout_seconds is not None:
            pairs.append(("timeout_seconds", step.timeout_seconds))
        if step.max_tasks is not None:
            pairs.append(("max_tasks", step.max_tasks))
        if step.from_failure is not None:
            pairs.append(("from_failure", step.from_failure))
        if step.requires is not None:
            pairs.append(("requires", tuple(req.to_toml() for req in step.requires)))
        lines += table("[[steps]]", pairs)
        for template in step.tasks:
            fields: list[tuple[str, object]] = [("title", template.title), ("type", template.task_type)]
            if template.description is not None:
                fields.append(("description", template.description))
            if template.criteria is not None:
                fields.append(("criteria", template.criteria))
            if template.labels:
                fields.append(("labels", template.labels))
            if template.workflow is not None:
                fields.append(("workflow", template.workflow))
            lines += table("[[steps.tasks]]", fields)
    for transition in workflow.transitions:
        pairs = [
            ("from", transition.from_step),
            ("trigger", transition.trigger),
            ("to", transition.to_step),
        ]
        if transition.carry_output:
            pairs.append(("carry_output", True))
        if transition.when:
            pairs.append(("when", transition.when))
        lines += table("[[transitions]]", pairs)
    for gate in workflow.gates:
        lines += table(
            "[[gates]]",
            [("trigger", gate.trigger), ("action", gate.action), ("message", gate.message)],
        )
    if workflow.fallback is not None:
        lines += table(
            "[fallback]",
            [("action", workflow.fallback.action), ("message", workflow.fallback.message)],
        )
    return "\n".join(lines)


def workflow_digest(workflow: WorkflowDefinition) -> str:
    """The SHA-256 of a workflow's text (:func:`workflow_text`): which definition it is."""

    return hashlib.sha256(workflow_text(workflow).encode("utf-8")).hexdigest()


def _optional_facts(data: Mapping[str, Any], path: Path) -> tuple[str, ...]:
    """A transition's ``when``: a non-empty list of facts, or none for the default."""

    if "when" not in data:
        return ()
    value = data["when"]
    if not isinstance(value, list) or not value or any(not isinstance(item, str) for item in value):
        raise WorkflowLoadError(
            f"{path}: `when` on a transition is a list of facts, such as [\"no_criteria\"]; "
            "leave it out for the default route."
        )
    return tuple(item.strip() for item in value)


def _duplicates(values: list[str]) -> set[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for value in values:
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    return duplicates


def _require_mapping(data: Mapping[str, Any], key: str, path: Path) -> dict[str, Any]:
    value = data[key]
    if not isinstance(value, dict):
        raise WorkflowLoadError(f"{path}: expected {key!r} to be a table.")
    return value


def _require_table_array(
    value: Any,
    key: str,
    path: Path,
    *,
    default: tuple[()] | tuple[dict[str, Any], ...] = (),
) -> tuple[dict[str, Any], ...]:
    if value is None:
        return tuple(default)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise WorkflowLoadError(f"{path}: expected {key!r} to be an array of tables.")
    return tuple(value)


def _require_string(data: Mapping[str, Any], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise WorkflowLoadError(f"{path}: expected {key!r} to be a string.")
    return value


def _require_bool(
    data: Mapping[str, Any],
    key: str,
    path: Path,
    *,
    default: bool,
) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise WorkflowLoadError(f"{path}: expected {key!r} to be a boolean.")
    return value
