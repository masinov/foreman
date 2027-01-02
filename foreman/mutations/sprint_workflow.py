"""A sprint's moves through its workflow, and the steps it runs (ADR-0053 decision 1).

A sprint has one path: the workflow its instance pinned when it was
activated (``definitions/sprint_workflow.py``). Its steps are three kinds:

- ``_builtin:run_tasks``: the engine's pass runs the sprint's tasks, each
  through its own workflow, under ``parallel_tasks``, their dependencies and
  their resources, only while the sprint is at this step. It ends, with the
  outcome ``done``, when every task of the sprint is done or cancelled.
- ``_builtin:human_gate``: the decision to finish. Under
  ``sprint_completion=auto`` the setting answers it (the move says
  ``policy``, with the setting); otherwise the sprint waits for a person,
  who is told once per set of finished tasks (``engine.sprint_ready`` and a
  ``sprint_resolved`` attention turn), and ``foreman sprint complete`` is
  the person's answer. A sprint waiting there whose tasks are no longer all
  finished (a task was added or reopened) goes back to its tasks step: the
  premise of the decision no longer holds.
- ``_builtin:command`` and ``_builtin:run_tests``: a check of the default
  branch's head, run by the engine (``engine/sprint_checks.py``, handed in
  as ``checks``) in a tree of its own; ``success`` or ``failure``. One that
  could not run blocks the sprint (a block of the sprint, ADR-0043) and is
  run again when a person lifts it.
- ``_builtin:create_tasks``: tasks created in the sprint, accepted by the
  step (ADR-0053 decision 5), from the step's templates or one fix task
  from a check's recorded failure (``sprint_tasks.py``); ``created``, or
  ``capped`` when its ``max_tasks`` leaves no room, and it creates nothing.
- ``_builtin:close_sprint``: what completing a sprint does (ADR-0025,
  ADR-0036, ADR-0037, ADR-0040): the sprint completed, its block lifted, its
  checkpoint, tag, changelog and copies; its facts are the tag and the
  commit (``engine_ran``). Where the setting made the decision, the engine
  says so (``engine.sprint_completed``) and starts the next planned sprint,
  or asks a person for more work when there is none; after a person's
  decision the next sprint waits for a person to start it.

Every move of a sprint is a transition written by ``move_task``, the
function that moves a task, with the sprint's step and visits in one
transaction (``store.write_sprint_place``).

**Caps.** A step of a sprint's workflow with ``max_visits`` that is entered
more often than that since a person last decided (a gate's answer, or a
person's move) does not run: it ends ``capped``, and the workflow routes
that, to a gate for a person in the shipped ``sprint_checked``. A person
finishing the sprint while a check's last result is a failure passes over
that check by name: the move is an override that records it
(``passed_over``); without the name the decision is refused.

This replaces ``SprintFlow`` (``engine/sprints.py``), which wrote a sprint's
life in code.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..definitions.roles import RoleDefinition
from ..definitions.sprint_workflow import SprintWorkflowError, pin_sprint_workflow
from ..definitions.workflows import (
    CAPPED,
    CHECK_ROLES,
    CLOSE_SPRINT_ROLE,
    CREATE_TASKS_ROLE,
    RUN_TASKS_ROLE,
    WorkflowDefinition,
    WorkflowStep,
)
from ..domain.errors import ForemanError
from ..domain.facts import ENGINE_ACTOR, ENGINE_RAN, Fact, make_fact, record_fact, said_level
from ..domain.holds import LevelBlock
from ..domain.models import FINISHED_TASK_STATUSES, Project, Sprint, utc_now_text
from ..domain.settings import settings_of
from ..domain.outcome_facts import run_records
from ..domain.transitions import NO_COMMIT, OVERRIDE, POLICY, STEP, fact_ref, move_task
from ..domain.workflow_instances import SprintPlace
from ..history.records import RunRecords
from ..notifications.delivery import NotificationDispatcher
from ..repo.git import GitError, head_sha
from ..store import ForemanStore
from ..store.workflow_instances import SprintMovedMeanwhile
from .checkpoint import Checkpoint, SprintCheckpoints
from .sprint_tasks import SprintTaskCreation, SprintTasksError, failing_checks

#: The role of the step a person or a setting decides at.
HUMAN_GATE_ROLE = "_builtin:human_gate"
#: The setting that answers a sprint's gate in a person's place (ADR-0025).
SPRINT_COMPLETION = "sprint_completion"

#: The outcome a tasks step ends with, and the one a sprint leaves a gate
#: with when its tasks are no longer all finished.
TASKS_DONE = "done"
TASKS_UNFINISHED = "unfinished"

#: How many steps one call moves a sprint through without a person: more is
#: a loop the workflow's routes make without anything changing.
_STEP_LIMIT = 32

#: What ``advance`` returns when a step created tasks and the sprint is back
#: at its tasks: the engine's pass goes on, and runs them.
MORE_TASKS = "more_tasks"
#: What ``advance`` returns when a check could not run and blocked the sprint.
HELD = "held"
#: What ``advance`` returns when a check waits for its resources (not blocked).
WAITING = "waiting"


class SprintWorkflowRefused(ForemanError):
    """A move of a sprint that its workflow does not allow now, with the reason."""


@dataclass(frozen=True, slots=True)
class Closed:
    """What the close did in the database, and its work outside it, to run now or after a proposal's writes."""

    sprint: Sprint
    #: The setting made the decision to finish (``sprint_completion=auto``), not a person.
    decided_by_policy: bool
    #: The checkpoint: the tag, the note, the changelog and the copies, and the close's facts.
    checkpoint: Callable[[], Checkpoint]


class SprintSteps:
    """Moves a project's sprints through their workflows, and runs their steps."""

    def __init__(
        self,
        store: ForemanStore,
        records: RunRecords | None = None,
        utc_now: Callable[[], datetime] | None = None,
        *,
        definitions: Callable[[str], tuple[Mapping[str, RoleDefinition], Mapping[str, WorkflowDefinition]]]
        | None = None,
        checks: Callable[[Project, Sprint, SprintPlace, WorkflowStep], Any] | None = None,
    ) -> None:
        self.store = store
        self.records = records or RunRecords(store, NotificationDispatcher(store))
        self.utc_now = utc_now or (lambda: datetime.now(timezone.utc))
        #: The roles and workflows to pin from, by project id: an engine's own, as
        #: they are now; without it, the project's (ADR-0024).
        self.definitions = definitions
        #: Runs a check of the sprint (a command or test step) and returns how
        #: it ended (``outcome``, ``detail``): the engine's
        #: (``engine/sprint_checks.py``). Without it a sprint at a check waits
        #: for an engine.
        self.checks = checks
        #: Why ``advance`` last returned ``waiting`` (a check waiting for its resources).
        self.last_wait_detail: str = ""

    def _pin(self, project: Project, sprint: Sprint):
        """The sprint's instance and definition, pinned from the engine's definitions, else the project's."""

        if self.definitions is not None:
            roles, workflows = self.definitions(project.id)
            try:
                return pin_sprint_workflow(self.store, sprint, project, roles=roles, workflows=workflows)
            except SprintWorkflowError:
                pass  # an engine run with a few definitions of its own: the project's have it
        return pin_sprint_workflow(self.store, sprint, project)

    # ── reading ───────────────────────────────────────────────────────────

    def fully_resolved(self, sprint: Sprint) -> bool:
        """True when the sprint has tasks and every one is done or cancelled: its tasks step ends."""

        tasks = self.store.list_tasks(sprint_id=sprint.id)
        return bool(tasks) and all(t.status in FINISHED_TASK_STATUSES for t in tasks)

    def runs_tasks(self, project: Project) -> bool:
        """Whether the engine's pass may run the active sprint's tasks: the sprint is at a tasks step.

        True with no active sprint (there is nothing of a sprint's to hold).
        A sprint active with no instance is adopted first.
        """

        sprint = self.store.get_active_sprint(project.id)
        if sprint is None:
            return True
        place, workflow = self.start(project, sprint)
        step = workflow.get_step(place.workflow_current_step or "")
        return step is not None and step.role == RUN_TASKS_ROLE

    # ── starting ──────────────────────────────────────────────────────────

    def start(
        self, project: Project, sprint: Sprint, *, reason: str | None = None, actor: str | None = None
    ) -> tuple[SprintPlace, WorkflowDefinition]:
        """The sprint's place and workflow; pinned, and put at the first step, when it has none.

        Called when a sprint is activated, and by the engine's pass for a
        sprint that was active before sprints ran through a workflow (it is
        adopted: ``reason`` says so). A sprint that has its place keeps it.
        ``actor`` is the person who started it, kept on the move.
        Raises :class:`SprintWorkflowError` when its workflow cannot be used.
        """

        _, workflow = self._pin(project, sprint)
        place = self.store.sprint_place(sprint.id)
        assert place is not None  # pinned above, and never deleted
        if place.workflow_current_step is None and sprint.status == "active":
            moves = self.store.transitions(sprint.id, owner_kind="sprint")
            why = reason if not moves else (reason or "the sprint is active again")
            self._move(project, place, workflow.entry_step, outcome="start", made_by=STEP, actor=actor, reason=why)
            try:
                self.store.write_sprint_place(place)
            except SprintMovedMeanwhile:
                place = self.store.sprint_place(sprint.id) or place
        return place, workflow

    def adopt(self, project: Project) -> None:
        """Give the active sprint its instance if it has none, and bring it back to its tasks when it must.

        Called at the start of the engine's pass. A sprint that was active
        when sprints began to run through a workflow gets its instance at
        its first step (its tasks); :meth:`advance` then moves it on to the
        step that matches its state. A sprint waiting at a gate whose tasks
        are no longer all finished goes back to the tasks step it came from.
        """

        sprint = self.store.get_active_sprint(project.id)
        if sprint is None:
            return
        place, workflow = self.start(
            project, sprint, reason="adopted: the sprint was active before sprints ran through a workflow"
        )
        step = workflow.get_step(place.workflow_current_step or "")
        if step is None or step.role != HUMAN_GATE_ROLE or self.fully_resolved(sprint):
            return
        tasks = self.store.list_tasks(sprint_id=sprint.id)
        if not tasks:
            return
        back = self._tasks_step_before(sprint, workflow, step)
        if back is None:
            return
        unfinished = [t.task_key or t.id for t in tasks if t.status not in FINISHED_TASK_STATUSES]
        self._move(
            project,
            place,
            back,
            outcome=TASKS_UNFINISHED,
            made_by=STEP,
            reason=f"not every task of the sprint is finished: {', '.join(unfinished)}",
        )
        try:
            self.store.write_sprint_place(place)
        except SprintMovedMeanwhile:
            pass  # another writer moved it: the next pass reads where

    # ── moving on ─────────────────────────────────────────────────────────

    def advance(self, project: Project, sprint: Sprint) -> str | None:
        """Move the active sprint through every step that needs no person, and run them.

        Returns:
            "tasks"           — at its tasks step, with tasks not finished.
            "more_tasks"      — a step created tasks and the sprint is back at
                                its tasks: the pass goes on and runs them.
            "sprint_resolved" — at a gate, waiting for a person's decision.
            "held"            — a check could not run: the sprint is blocked.
            "check"           — at a check, with no engine here to run it.
            None              — closed, and the next sprint is active: the pass goes on.
            "idle"            — closed with no sprint after it, or the sprint ended.
        """

        self.last_wait_detail = ""
        created = False
        for _ in range(_STEP_LIMIT):
            # A check may run for long: each step uses the settings of now (FOR-F174).
            project = self.store.get_project(project.id) or project
            place, workflow = self.start(project, sprint)
            step = workflow.get_step(place.workflow_current_step or "")
            if step is None:
                return "idle"
            try:
                if step.max_visits is not None and step.role != HUMAN_GATE_ROLE:
                    visits = self.visits_since_a_person(sprint, step.id)
                    if visits > step.max_visits:
                        self._follow(
                            project, place, workflow, step, CAPPED, made_by=STEP,
                            reason=(
                                f"step {step.id!r} was entered {visits} times since a person last "
                                f"decided, past its max_visits = {step.max_visits}"
                            ),
                        )
                        continue
                if step.role == RUN_TASKS_ROLE:
                    if not self.fully_resolved(sprint):
                        return MORE_TASKS if created else "tasks"
                    self._follow(project, place, workflow, step, TASKS_DONE, made_by=STEP)
                    continue
                if step.role in CHECK_ROLES:
                    if self.checks is None:
                        return "check"
                    ended = self.checks(project, sprint, place, step)
                    if ended.outcome == WAITING:
                        self.last_wait_detail = ended.detail
                        return WAITING
                    if ended.outcome not in ("success", "failure"):
                        self._block(sprint, step, ended.detail)
                        return HELD
                    self._follow(
                        project, place, workflow, step, ended.outcome, made_by=STEP, run_id=ended.run_id,
                        rested_on=self._check_result(sprint, ended.run_id, ended.outcome),
                    )
                    continue
                if step.role == CREATE_TASKS_ROLE:
                    # The tasks, their origins, the step's fact and its move: one write.
                    try:
                        with self._one_write():
                            made = SprintTaskCreation(self.store, utc_now=self.utc_now).create(
                                project, sprint, place, workflow, step, subject=self._subject(project)
                            )
                            self._follow(
                                project, place, workflow, step, made.outcome, made_by=STEP, reason=made.reason,
                                # The fact of what it created, queued on the place; none when it created none.
                                rested_on=[fact_ref(fact.id) for fact in place.pending_facts],
                            )
                    except SprintTasksError as exc:
                        self._block(sprint, step, str(exc))
                        return HELD
                    created = created or bool(made.tasks)
                    continue
                if step.role == HUMAN_GATE_ROLE:
                    if step.policy == SPRINT_COMPLETION and settings_of(project).sprint_completion == "auto":
                        self._follow(
                            project, place, workflow, step, "approve",
                            made_by=POLICY, actor=f"{SPRINT_COMPLETION}=auto",
                        )
                        continue
                    self._announce_resolved(sprint, step.id, place.visit_number(step.id))
                    return "sprint_resolved"
                if step.role == CLOSE_SPRINT_ROLE:
                    closed = self.close(project, sprint, place, step)
                    closed.checkpoint()
                    return self.after_close(project, closed)
            except SprintMovedMeanwhile:
                fresh = self.store.get_sprint(sprint.id)
                if fresh is None or fresh.status != "active":
                    return "idle"
                sprint = fresh
                continue
            raise SprintWorkflowError(
                f"Sprint {sprint.title!r} is at step {step.id!r} ({step.role}), which a sprint does not run."
            )
        raise SprintWorkflowError(
            f"Sprint {sprint.title!r} moved through {_STEP_LIMIT} steps without stopping: its workflow loops."
        )

    def answer(
        self,
        project: Project,
        sprint: Sprint,
        *,
        actor: str,
        note: str | None = None,
        pass_over: Sequence[str] = (),
    ) -> Closed:
        """A person's decision to finish the sprint (``foreman sprint complete``): the gate's ``approve``.

        The tasks step ends first if every task is done or cancelled (a pass
        may not have run since); a sprint with tasks still to finish is
        refused, as before. The person's answer is the gate's outcome, with
        the person named, and a ``gate.decision`` fact; the close then runs.
        Its work outside the database is returned, for the caller to run now
        or after its other writes.

        A check of the sprint whose last result is a failure is passed over
        only by its step's name in ``pass_over``: the move is then an
        override (``made_by`` ``override``) that records each check passed
        over, with the result it passed over. Without it the decision is
        refused; a name that is not a failing check is refused too.
        """

        for _ in range(_STEP_LIMIT):
            place, workflow = self.start(project, sprint)
            step = workflow.get_step(place.workflow_current_step or "")
            if step is None:
                raise SprintWorkflowRefused(f"Sprint {sprint.title!r} is not at a step of its workflow.")
            if step.role == RUN_TASKS_ROLE:
                unresolved = [
                    task.task_key or task.id
                    for task in self.store.list_tasks(sprint_id=sprint.id)
                    if task.status not in FINISHED_TASK_STATUSES
                ]
                if unresolved:
                    raise SprintWorkflowRefused(
                        "Sprint cannot be completed while unresolved tasks remain: "
                        + ", ".join(unresolved)
                        + ". Finish or cancel them, or cancel the sprint."
                    )
                route = workflow.find_transition(step.id, TASKS_DONE)
                after = workflow.get_step(route.to_step) if route is not None else None
                if after is not None and after.role not in (HUMAN_GATE_ROLE, CLOSE_SPRINT_ROLE):
                    # A refused decision moves nothing: the engine runs the step next.
                    raise SprintWorkflowRefused(
                        f"Sprint {sprint.title!r} runs {after.id!r} ({after.role}) after its tasks: "
                        "the engine runs it, and a person decides at the gate after it."
                    )
                self._follow(project, place, workflow, step, TASKS_DONE, made_by=STEP)
                continue
            if step.role == HUMAN_GATE_ROLE:
                passed = self._passed_over(sprint, workflow, pass_over)
                decision = record_fact(
                    place,
                    "gate.decision",
                    {"decision": "approve", **({"note": note} if note else {})},
                    level=said_level(actor),
                    actor=actor,
                    step=step.id,
                    subject=self._subject(project),
                )
                if passed:
                    route = workflow.find_transition(step.id, "approve")
                    if route is None:
                        raise SprintWorkflowRefused(
                            f"Step {step.id!r} of workflow {workflow.id!r} has no route for 'approve'."
                        )
                    names = ", ".join(str(entry["check"]) for entry in passed)
                    self._move(
                        project, place, route.to_step, outcome="approve", made_by=OVERRIDE, actor=actor,
                        reason=note or f"finished with the check {names} failing: passed over",
                        led_to={"step": step.id, "outcome": "approve"},
                        passed_over=passed,
                        rested_on=[fact_ref(decision.id)],
                    )
                    self.store.write_sprint_place(place)
                else:
                    self._follow(
                        project, place, workflow, step, "approve", made_by=STEP, actor=actor,
                        rested_on=[fact_ref(decision.id)],
                    )
                continue
            if step.role == CLOSE_SPRINT_ROLE:
                return self.close(project, sprint, place, step)
            raise SprintWorkflowRefused(
                f"Sprint {sprint.title!r} is at step {step.id!r} ({step.role}): its workflow finishes it, "
                "not a person's decision now."
            )
        raise SprintWorkflowRefused(f"Sprint {sprint.title!r}: its workflow loops without reaching its close.")

    def send_back(self, project: Project, sprint: Sprint, *, actor: str, note: str | None = None) -> None:
        """A person sends the sprint back from a gate (``foreman sprint send-back``): the gate's ``deny``.

        Where the workflow routes it: to the tasks, in the shipped workflows.
        A person's decision: the caps of the sprint's steps count again from
        it. Refused when the sprint is not at a gate, or its gate routes no ``deny``.
        """

        place, workflow = self.start(project, sprint)
        step = workflow.get_step(place.workflow_current_step or "")
        if step is None or step.role != HUMAN_GATE_ROLE:
            where = f"step {step.id!r} ({step.role})" if step is not None else "no step"
            raise SprintWorkflowRefused(
                f"Sprint {sprint.title!r} is at {where}, not at a gate: there is nothing to send back from."
            )
        if workflow.find_transition(step.id, "deny") is None:
            raise SprintWorkflowRefused(
                f"Gate {step.id!r} of workflow {workflow.id!r} has no route for 'deny': "
                "it cannot send the sprint back."
            )
        decision = record_fact(
            place,
            "gate.decision",
            {"decision": "deny", **({"note": note} if note else {})},
            level=said_level(actor),
            actor=actor,
            step=step.id,
            subject=self._subject(project),
        )
        self._follow(
            project, place, workflow, step, "deny", made_by=STEP, actor=actor, reason=note,
            rested_on=[fact_ref(decision.id)],
        )

    def visits_since_a_person(self, sprint: Sprint, step_id: str) -> int:
        """How often the sprint entered ``step_id`` since a person last decided: what its ``max_visits`` caps.

        A person's decision is a gate's answer by a person (a move the step
        made with a person named) or a person's move (``override``); the
        visit a person's move made counts.
        """

        count = 0
        for move in reversed(self.store.transitions(sprint.id, owner_kind="sprint")):
            if move.to_step == step_id:
                count += 1
            if move.made_by == OVERRIDE or (move.made_by == STEP and move.actor):
                break
        return count

    def _passed_over(
        self, sprint: Sprint, workflow: WorkflowDefinition, pass_over: Sequence[str]
    ) -> tuple[dict[str, Any], ...]:
        """The checks a person's decision to finish passes over: each failing one, named; refused otherwise."""

        failing = failing_checks(self.store, sprint, workflow)
        wanted = [name.strip() for name in pass_over if name and name.strip()]
        unknown = [name for name in wanted if name not in failing]
        if unknown:
            known = ", ".join(sorted(failing)) or "none"
            raise SprintWorkflowRefused(
                f"{', '.join(map(repr, unknown))} is not a check of sprint {sprint.title!r} whose last "
                f"result is a failure; a decision passes over only those (failing now: {known})."
            )
        missing = [name for name in failing if name not in wanted]
        if missing:
            said = "; ".join(failing[name]["said"] for name in missing)
            flags = " ".join(f"--pass-over {name}" for name in missing)
            raise SprintWorkflowRefused(
                f"Sprint {sprint.title!r} has a check whose last result is a failure: {said}. "
                f"Finishing it passes over the check; say so by its name ({flags})."
            )
        return tuple(failing[name]["passed_over"] for name in wanted)

    def _block(self, sprint: Sprint, step: WorkflowStep, detail: str) -> None:
        """Block the sprint (ADR-0043) when a step could not do its work; lifting it runs the step again."""

        if self.store.get_sprint_block(sprint.id) is not None:
            return
        reason = (
            f"The sprint's step {step.id!r} ({step.role}) could not do its work: {detail.strip()} "
            "Unblock the sprint to run it again."
        )
        self.store.set_level_block(
            LevelBlock(
                scope="sprint",
                scope_id=sprint.id,
                project_id=sprint.project_id,
                reason=reason,
                set_by=ENGINE_ACTOR,
                set_at=utc_now_text(),
            )
        )
        self.records.emit_sprint_event(
            sprint, "engine.sprint_blocked", {"sprint_id": sprint.id, "step": step.id, "reason": reason}
        )
        self.emit_attention(sprint)

    # ── the close ─────────────────────────────────────────────────────────

    def close(self, project: Project, sprint: Sprint, place: SprintPlace, step: WorkflowStep) -> Closed:
        """The close step: the sprint completed and its block lifted, with its move, in one write.

        The checkpoint (the tag, and the note, changelog and copies committed
        before it, spec 6.4) is work outside the database: it is returned,
        and records its facts (``sprint.tag``, ``sprint.commit``) when it runs.
        """

        moves = self.store.transitions(sprint.id, owner_kind="sprint")
        into = next((move for move in reversed(moves) if move.to_step == step.id), None)
        decided_by_policy = into is not None and into.made_by == POLICY
        visit = place.visit_number(step.id)
        now = self.utc_now().isoformat()
        sprint.status = "completed"
        sprint.started_at = sprint.started_at or now
        sprint.completed_at = now
        self._move(project, place, None, outcome="success", made_by=STEP)
        with self._one_write():
            self.store.write_sprint_place(place)
            self.store.save_sprint(sprint)
            # A block does not outlive what it was set on (ADR-0043): a
            # reopened sprint starts unblocked.
            self.store.delete_level_block("sprint", sprint.id)
        if decided_by_policy:
            self.records.emit_sprint_event(
                sprint, "engine.sprint_completed", {"sprint_id": sprint.id, "sprint_title": sprint.title}
            )

        def checkpoint() -> Checkpoint:
            return SprintCheckpoints(self.store, self.records).record(
                project, sprint, facts=lambda made: self._close_facts(project, sprint, step.id, visit, made)
            )

        return Closed(sprint=sprint, decided_by_policy=decided_by_policy, checkpoint=checkpoint)

    def after_close(self, project: Project, closed: Closed) -> str | None:
        """After a close the setting decided: the next planned sprint started, or a person asked for more.

        After a person's decision the next sprint waits for a person to
        start it (owner, 2026-11-21). Returns None when a sprint was started,
        "idle" otherwise.
        """

        if not closed.decided_by_policy:
            return "idle"
        next_sprint = self.store.get_next_planned_sprint(project.id)
        if next_sprint is None:
            # Work is exhausted; the manager may want to plan more.
            self.emit_attention(closed.sprint)
            return "idle"
        # A next sprint a user blocked is started all the same and holds
        # everything in it (ADR-0043): Unblock lets it run, with nobody
        # having to start it as well.
        next_sprint.status = "active"
        next_sprint.started_at = self.utc_now().isoformat()
        next_sprint.completed_at = None
        self.store.save_sprint(next_sprint)
        self.records.emit_sprint_event(
            next_sprint,
            "engine.sprint_started",
            {"sprint_id": next_sprint.id, "sprint_title": next_sprint.title},
        )
        self.start(project, next_sprint)
        checkpoints = SprintCheckpoints(self.store, self.records)
        if checkpoints.copies_on(project):
            checkpoints.write_copies(project, next_sprint, why=f"{next_sprint.title} started")
        return None

    @staticmethod
    def _close_facts(
        project: Project, sprint: Sprint, step: str, visit: int | None, made: Checkpoint
    ) -> list[Fact]:
        """The close's facts: the tag, and the commit of the note, changelog and copies (``engine_ran``)."""

        facts: list[Fact] = []
        common = dict(
            project_id=project.id,
            owner_id=sprint.id,
            owner_kind="sprint",
            level=ENGINE_RAN,
            actor=ENGINE_ACTOR,
            step=step,
            visit=visit,
        )
        if made.commit_sha:
            value: dict[str, object] = {"sha": made.commit_sha, "paths": list(made.committed_paths)}
            if made.note_path:
                value["note_path"] = made.note_path
            if made.changelog_path:
                value["changelog_path"] = made.changelog_path
            facts.append(make_fact(name="sprint.commit", value=value, subject=made.commit_sha, **common))
        if made.tag and made.sha:
            value = {"tag": made.tag, "sha": made.sha}
            if made.remote:
                value["remote"] = made.remote
            facts.append(make_fact(name="sprint.tag", value=value, subject=made.sha, **common))
        return facts

    @contextmanager
    def _one_write(self) -> Iterator[None]:
        """One transaction, or the one a caller holds (a proposal applied whole)."""

        if getattr(self.store._connection, "_atomic", False):
            yield
            return
        with self.store.atomic():
            yield

    # ── a person's other moves ────────────────────────────────────────────

    def cancel(self, project: Project, sprint: Sprint, *, actor: str, reason: str | None = None) -> None:
        """A person cancels an active sprint: its instance leaves its step (``override``)."""

        place = self.store.sprint_place(sprint.id)
        if place is None or place.workflow_current_step is None:
            return
        self._move(project, place, None, outcome="cancel", made_by=OVERRIDE, actor=actor, reason=reason or "cancel")
        self.store.write_sprint_place(place)

    def reopen(self, project: Project, sprint: Sprint, *, actor: str) -> None:
        """A person reopens a finished sprint: back to its first step (``override``), with the workflow it pinned."""

        place = self.store.sprint_place(sprint.id)
        if place is None:
            self.start(project, sprint)
            return
        if place.workflow_current_step is not None:
            return
        _, workflow = self._pin(project, sprint)
        self._move(project, place, workflow.entry_step, outcome="reopen", made_by=OVERRIDE, actor=actor, reason="reopen")
        self.store.write_sprint_place(place)

    # ── announcing ────────────────────────────────────────────────────────

    def _announce_resolved(self, sprint: Sprint, step: str | None = None, visit: int | None = None) -> None:
        """Say once per resolution that the sprint waits at a gate for a person.

        ``engine.sprint_ready`` carries the ids of the tasks that resolved the
        sprint, and the gate and its visit. A later pass over the same adds
        nothing; a task added, run and finished changes the set, and a new
        visit of a gate is a new wait, so the sprint is announced again.
        """

        task_ids = sorted(t.id for t in self.store.list_tasks(sprint_id=sprint.id))
        previous = self.store.list_sprint_events(sprint.id, event_types=["engine.sprint_ready"])
        said = previous[-1].payload if previous else None
        if said is not None and said.get("task_ids") == task_ids and (
            # One written before it named its gate is of the same wait: not said again.
            "step" not in said
            or (said.get("step") == step and said.get("visit") == visit)
        ):
            return
        payload: dict[str, Any] = {"sprint_id": sprint.id, "sprint_title": sprint.title, "task_ids": task_ids}
        if step is not None:
            payload.update(step=step, visit=visit)
        self.records.emit_sprint_event(sprint, "engine.sprint_ready", payload)
        self.emit_attention(sprint)

    def emit_attention(self, sprint: Sprint) -> None:
        """Raise one ``sprint_resolved`` attention turn: the next move is a person's.

        A sprint waiting at its decision to finish, or one the setting
        finished with no sprint after it. The turn is the sprint's: the
        digest leads with the sprint handoff, not a single task.
        """

        self.records.emit_sprint_attention(sprint, "sprint_resolved")

    # ── moves ─────────────────────────────────────────────────────────────

    def _follow(
        self,
        project: Project,
        place: SprintPlace,
        workflow: WorkflowDefinition,
        step: WorkflowStep,
        outcome: str,
        *,
        made_by: str,
        actor: str | None = None,
        reason: str | None = None,
        run_id: str | None = None,
        rested_on: Sequence[Mapping[str, str]] = (),
    ) -> None:
        """Take the route of ``step``'s ``outcome`` and write the move, with what is queued on the place."""

        route = workflow.find_transition(step.id, outcome)
        if route is None:
            raise SprintWorkflowRefused(
                f"Step {step.id!r} of workflow {workflow.id!r} has no route for the outcome {outcome!r}."
            )
        self._move(
            project, place, route.to_step, outcome=outcome, made_by=made_by, actor=actor,
            reason=reason, run_id=run_id, again=route.to_step == step.id, rested_on=rested_on,
        )
        self.store.write_sprint_place(place)

    def _move(
        self,
        project: Project,
        place: SprintPlace,
        to_step: str | None,
        *,
        outcome: str,
        made_by: str,
        actor: str | None = None,
        reason: str | None = None,
        run_id: str | None = None,
        again: bool = False,
        led_to: Mapping[str, Any] | None = None,
        passed_over: tuple[Mapping[str, Any], ...] | None = None,
        rested_on: Sequence[Mapping[str, str]] = (),
    ) -> None:
        """Move the sprint's place (``move_task``) and count the visit of the step it enters."""

        moved = move_task(
            place,
            to_step,
            made_by=made_by,
            outcome=outcome,
            actor=actor,
            reason=reason,
            subject=self._subject(project),
            run_id=run_id,
            again=again,
            led_to=led_to,
            passed_over=passed_over,
            rested_on=rested_on,
        )
        if moved is not None:
            place.enter(to_step)

    def _check_result(self, sprint: Sprint, run_id: str | None, outcome: str) -> Sequence[Mapping[str, str]]:
        """The result a check's outcome was read from: the fact its run wrote (``domain/outcome_facts.py``)."""

        if run_id is None:
            return ()
        return run_records(self.store.facts(sprint.id, owner_kind="sprint", run_id=run_id), outcome)

    def _tasks_step_before(
        self, sprint: Sprint, workflow: WorkflowDefinition, step: WorkflowStep
    ) -> str | None:
        """The tasks step the sprint reached ``step`` from: its last move into it, else the workflow's first."""

        for move in reversed(self.store.transitions(sprint.id, owner_kind="sprint")):
            if move.to_step == step.id:
                came = workflow.get_step(move.from_step or "")
                if came is not None and came.role == RUN_TASKS_ROLE:
                    return came.id
                break
        tasks_steps = workflow.steps_of_role(RUN_TASKS_ROLE)
        return tasks_steps[0].id if tasks_steps else None

    @staticmethod
    def _subject(project: Project) -> str:
        """What a sprint's move is about: the default branch's head, or ``NO_COMMIT`` when it cannot be read."""

        try:
            sha = head_sha(Path(project.repo_path), f"refs/heads/{project.default_branch}")
        except (GitError, OSError):
            sha = None
        return sha or NO_COMMIT


__all__ = ["Closed", "SprintSteps", "SprintWorkflowRefused"]
