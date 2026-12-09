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

This replaces ``SprintFlow`` (``engine/sprints.py``), which wrote a sprint's
life in code.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..definitions.roles import RoleDefinition
from ..definitions.sprint_workflow import SprintWorkflowError, pin_sprint_workflow
from ..definitions.workflows import (
    CLOSE_SPRINT_ROLE,
    RUN_TASKS_ROLE,
    WorkflowDefinition,
    WorkflowStep,
)
from ..domain.errors import ForemanError
from ..domain.facts import ENGINE_ACTOR, ENGINE_RAN, PERSON_SAID, Fact, make_fact, record_fact
from ..domain.models import FINISHED_TASK_STATUSES, Project, Sprint
from ..domain.settings import settings_of
from ..domain.transitions import NO_COMMIT, OVERRIDE, POLICY, STEP, move_task
from ..domain.workflow_instances import SprintPlace
from ..history.records import RunRecords
from ..notifications.delivery import NotificationDispatcher
from ..repo.git import GitError, head_sha
from ..store import ForemanStore
from ..store.workflow_instances import SprintMovedMeanwhile
from .checkpoint import Checkpoint, SprintCheckpoints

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
        definitions: Callable[[], tuple[Mapping[str, RoleDefinition], Mapping[str, WorkflowDefinition]]]
        | None = None,
    ) -> None:
        self.store = store
        self.records = records or RunRecords(store, NotificationDispatcher(store))
        self.utc_now = utc_now or (lambda: datetime.now(timezone.utc))
        #: The roles and workflows to pin from: an engine's own; without it, the project's (ADR-0024).
        self.definitions = definitions

    def _pin(self, project: Project, sprint: Sprint):
        """The sprint's instance and definition, pinned from the engine's definitions, else the project's."""

        if self.definitions is not None:
            roles, workflows = self.definitions()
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
        self, project: Project, sprint: Sprint, *, reason: str | None = None
    ) -> tuple[SprintPlace, WorkflowDefinition]:
        """The sprint's place and workflow; pinned, and put at the first step, when it has none.

        Called when a sprint is activated, and by the engine's pass for a
        sprint that was active before sprints ran through a workflow (it is
        adopted: ``reason`` says so). A sprint that has its place keeps it.
        Raises :class:`SprintWorkflowError` when its workflow cannot be used.
        """

        _, workflow = self._pin(project, sprint)
        place = self.store.sprint_place(sprint.id)
        assert place is not None  # pinned above, and never deleted
        if place.workflow_current_step is None and sprint.status == "active":
            moves = self.store.transitions(sprint.id, owner_kind="sprint")
            why = reason if not moves else (reason or "the sprint is active again")
            self._move(project, place, workflow.entry_step, outcome="start", made_by=STEP, reason=why)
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
            "sprint_resolved" — at a gate, waiting for a person's decision.
            None              — closed, and the next sprint is active: the pass goes on.
            "idle"            — closed with no sprint after it, or the sprint ended.
        """

        for _ in range(_STEP_LIMIT):
            place, workflow = self.start(project, sprint)
            step = workflow.get_step(place.workflow_current_step or "")
            if step is None:
                return "idle"
            try:
                if step.role == RUN_TASKS_ROLE:
                    if not self.fully_resolved(sprint):
                        return "tasks"
                    self._follow(project, place, workflow, step, TASKS_DONE, made_by=STEP)
                    continue
                if step.role == HUMAN_GATE_ROLE:
                    if step.policy == SPRINT_COMPLETION and settings_of(project).sprint_completion == "auto":
                        self._follow(
                            project, place, workflow, step, "approve",
                            made_by=POLICY, actor=f"{SPRINT_COMPLETION}=auto",
                        )
                        continue
                    self._announce_resolved(sprint)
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

    def answer(self, project: Project, sprint: Sprint, *, actor: str, note: str | None = None) -> Closed:
        """A person's decision to finish the sprint (``foreman sprint complete``): the gate's ``approve``.

        The tasks step ends first if every task is done or cancelled (a pass
        may not have run since); a sprint with tasks still to finish is
        refused, as before. The person's answer is the gate's outcome, with
        the person named, and a ``gate.decision`` fact; the close then runs.
        Its work outside the database is returned, for the caller to run now
        or after its other writes.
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
                self._follow(project, place, workflow, step, TASKS_DONE, made_by=STEP)
                continue
            if step.role == HUMAN_GATE_ROLE:
                record_fact(
                    place,
                    "gate.decision",
                    {"decision": "approve", **({"note": note} if note else {})},
                    level=PERSON_SAID,
                    actor=actor,
                    step=step.id,
                    subject=self._subject(project),
                )
                self._follow(project, place, workflow, step, "approve", made_by=STEP, actor=actor)
                continue
            if step.role == CLOSE_SPRINT_ROLE:
                return self.close(project, sprint, place, step)
            raise SprintWorkflowRefused(
                f"Sprint {sprint.title!r} is at step {step.id!r} ({step.role}): its workflow finishes it, "
                "not a person's decision now."
            )
        raise SprintWorkflowRefused(f"Sprint {sprint.title!r}: its workflow loops without reaching its close.")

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

    def _announce_resolved(self, sprint: Sprint) -> None:
        """Say once per resolution that the sprint is ready to be finished.

        ``engine.sprint_ready`` carries the ids of the tasks that resolved the
        sprint. A later pass over the same set adds nothing; a task added,
        run and finished changes the set, so the sprint is announced again.
        """

        task_ids = sorted(t.id for t in self.store.list_tasks(sprint_id=sprint.id))
        previous = self.store.list_sprint_events(sprint.id, event_types=["engine.sprint_ready"])
        if previous and previous[-1].payload.get("task_ids") == task_ids:
            return
        self.records.emit_sprint_event(
            sprint,
            "engine.sprint_ready",
            {"sprint_id": sprint.id, "sprint_title": sprint.title, "task_ids": task_ids},
        )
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
    ) -> None:
        """Take the route of ``step``'s ``outcome`` and write the move."""

        route = workflow.find_transition(step.id, outcome)
        if route is None:
            raise SprintWorkflowRefused(
                f"Step {step.id!r} of workflow {workflow.id!r} has no route for the outcome {outcome!r}."
            )
        self._move(project, place, route.to_step, outcome=outcome, made_by=made_by, actor=actor)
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
        )
        if moved is not None:
            place.enter(to_step)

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
