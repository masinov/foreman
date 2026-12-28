"""A sprint's lifecycle and fields: create, edit, move, finish, delete.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..domain.models import (
    Project,
    Sprint,
    SprintStatus,
    Task,
)
from .base import MutationBase, MutationError, slug_id
from ..definitions.sprint_workflow import SprintWorkflowError
from ..definitions.layers import project_definitions
from ..definitions.roles import RoleLoadError
from ..definitions.workflow_choice import sprint_workflow_error
from ..definitions.workflows import WorkflowLoadError
from ..domain.actors import person_actor
from ..domain.settings import SettingsError, settings_of
from ..store.workflow_instances import SprintMovedMeanwhile
from .checkpoint import SprintCheckpoints
from .sprint_workflow import Closed, SprintSteps, SprintWorkflowRefused

#: Where a sprint may go from each status.
SPRINT_TRANSITIONS: dict[str, tuple[SprintStatus, ...]] = {
    "planned": ("active", "cancelled"),
    "active": ("completed", "cancelled"),
    # A finished sprint may be reopened (owner, 2026-11-18); a cancelled one
    # may not.
    "completed": ("active",),
    "cancelled": (),
}

#: How many tasks a refusal to delete their sprint names before it counts the rest.
_NAMED_TASKS = 5

#: Sprint fields a person may edit outside its lifecycle. ``workflow`` is the
#: workflow the sprint names, until it is activated (ADR-0053 decision 1).
SPRINT_EDIT_FIELDS: tuple[str, ...] = ("title", "goal", "order_index", "workflow")


@dataclass(frozen=True)
class SprintRemoval:
    """What deleting a sprint did to its tasks' worktrees and frozen keep-refs."""

    sprint: Sprint
    removed_worktrees: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def warning(self) -> str | None:
        return "\n".join(self.warnings) if self.warnings else None


class SprintMutations(MutationBase):
    """Changes to sprints."""

    def transition_sprint(
        self,
        sprint: Sprint,
        target_status: str,
        *,
        pass_over: Sequence[str] = (),
        note: str | None = None,
    ) -> Sprint:
        """Move a sprint to ``target_status``. Moving it where it already is changes nothing.

        Completing it is a person's decision at its gate: ``pass_over`` names
        each check of the sprint whose last result is a failure that the
        decision passes over (``SprintSteps.answer``), and ``note`` is its reason.
        """

        if sprint.is_backlog:
            raise MutationError(
                "The backlog is not a sprint: it cannot be activated, completed or cancelled."
            )
        if sprint.status == target_status:
            return sprint
        allowed = SPRINT_TRANSITIONS.get(sprint.status, ())
        if target_status not in allowed:
            raise MutationError(
                f"Cannot transition sprint from '{sprint.status}' to '{target_status}'. "
                f"Allowed: {list(allowed) or 'none'}."
            )
        if target_status == "active":
            active = self.store.get_active_sprint(sprint.project_id)
            if active is not None and active.id != sprint.id:
                raise MutationError(
                    f"Sprint '{active.title}' is already active. "
                    "Complete or cancel it before activating another sprint."
                )
        project = self.store.get_project(sprint.project_id)
        if project is None:
            raise MutationError(f"Sprint {sprint.title!r} belongs to no project.")
        steps = SprintSteps(self.store, utc_now=self._now)
        who = person_actor(self.person.id) if self.person is not None else self._who()
        if target_status == "completed":
            # The person's answer at the decision to finish (ADR-0053
            # decision 1): the sprint's workflow closes it, as the engine's
            # pass does where the setting decides.
            if sprint.status != "active":
                raise MutationError(
                    f"Cannot transition sprint from '{sprint.status}' to 'completed'. "
                    "Only an active sprint is finished, by its workflow."
                )
            try:
                closed = steps.answer(project, sprint, actor=who, note=note, pass_over=pass_over)
            except (SprintWorkflowRefused, SprintWorkflowError, SprintMovedMeanwhile) as exc:
                raise MutationError(str(exc)) from exc
            self._checkpoint(closed)
            return closed.sprint
        now = self._now().isoformat()
        was = sprint.status
        sprint.status = target_status  # type: ignore[assignment]
        if target_status == "active":
            sprint.started_at = sprint.started_at or now
            sprint.completed_at = None
        if target_status == "cancelled":
            sprint.completed_at = now
        try:
            with self._one_transaction():
                self.store.save_sprint(sprint)
                if target_status == "cancelled":
                    # A block does not outlive what it was set on (ADR-0043).
                    self.store.delete_level_block("sprint", sprint.id)
                    steps.cancel(project, sprint, actor=who)
                elif was == "completed":
                    steps.reopen(project, sprint, actor=who)
                else:
                    # The sprint's workflow is pinned when it is activated.
                    steps.start(project, sprint, actor=who)
        except (SprintWorkflowError, SprintMovedMeanwhile) as exc:
            sprint.status = was  # type: ignore[assignment]
            raise MutationError(str(exc)) from exc
        if target_status == "active":
            self._copies_on_start(sprint)
        return sprint

    def send_back_sprint(self, sprint: Sprint, *, note: str | None = None) -> Sprint:
        """A person sends an active sprint back from the gate it waits at (its ``deny``): to its tasks."""

        if sprint.is_backlog or sprint.status != "active":
            raise MutationError("Only an active sprint waiting at a gate can be sent back.")
        project = self.store.get_project(sprint.project_id)
        if project is None:
            raise MutationError(f"Sprint {sprint.title!r} belongs to no project.")
        who = person_actor(self.person.id) if self.person is not None else self._who()
        try:
            SprintSteps(self.store, utc_now=self._now).send_back(
                project, sprint, actor=who, note=(note or "").strip() or None
            )
        except (SprintWorkflowRefused, SprintWorkflowError, SprintMovedMeanwhile) as exc:
            raise MutationError(str(exc)) from exc
        return sprint

    def _copies_on_start(self, sprint: Sprint) -> None:
        """Write the status and sprint copies where the project asks for them (ADR-0040).

        Work outside the database, like the checkpoint: deferred for a proposal.
        """

        project = self.store.get_project(sprint.project_id)
        if project is None:
            return
        checkpoints = SprintCheckpoints(self.store)
        if not checkpoints.copies_on(project):
            return

        def make() -> str | None:
            made = checkpoints.write_copies(project, sprint, why=f"{sprint.title} started")
            return None if made.problem is None else f"The sprint started but its copies were not written: {made.problem}"

        if self.defer_side_effects:
            self.deferred.append(make)
        else:
            make()

    def _checkpoint(self, closed: Closed) -> None:
        """Make the closed sprint's checkpoint (spec 6.4): its tag, and its note, changelog and copies.

        Work outside the database: a proposal applies it after its changes
        are written (``defer_side_effects``).
        """

        def make() -> str | None:
            made = closed.checkpoint()
            return None if made.problem is None else f"The sprint is finished but not tagged: {made.problem}"

        if self.defer_side_effects:
            self.deferred.append(make)
        else:
            make()

    def _check_sprint_workflow(self, project: Project, wanted: object) -> str | None:
        """The workflow a sprint is to name, or None for the project's: a sprint's workflow it can use."""

        if wanted is None or (isinstance(wanted, str) and not wanted.strip()):
            return None
        if not isinstance(wanted, str):
            raise MutationError(f"A workflow is named by its id, got {wanted!r}.")
        workflow_id = wanted.strip()
        try:
            workflows = project_definitions(self.store, project.id).workflows
            settings = settings_of(project)
        except (RoleLoadError, WorkflowLoadError, SettingsError) as exc:
            raise MutationError(f"The project's workflows could not be read: {exc}") from exc
        refused = sprint_workflow_error(self.store, project, workflow_id, workflows, settings)
        if refused is not None:
            raise MutationError(refused)
        return workflow_id

    def create_sprint(
        self, project: Project, *, title: str, goal: str | None = None, workflow: str | None = None
    ) -> Sprint:
        """Create a planned sprint at the end of the project's queue, naming its workflow or not."""

        clean = (title or "").strip()
        if not clean:
            raise MutationError("Sprint title is required.")
        existing = self.store.list_sprints(project.id)
        sprint = Sprint(
            id=slug_id("sprint", clean, self.store.get_sprint),
            project_id=project.id,
            title=clean,
            goal=(goal or "").strip() or None,
            status="planned",
            order_index=max((s.order_index for s in existing), default=-1) + 1,
            created_at=self._now().isoformat(),
            named_workflow=self._check_sprint_workflow(project, workflow),
        )
        self.store.save_sprint(sprint)
        return sprint

    def edit_sprint(self, sprint: Sprint, changes: Mapping[str, Any]) -> Sprint:
        """Change a sprint's title, goal or place in the queue (``SPRINT_EDIT_FIELDS``)."""

        if sprint.is_backlog:
            raise MutationError("The backlog is not a sprint and cannot be edited.")
        unknown = sorted(set(changes) - set(SPRINT_EDIT_FIELDS))
        if unknown:
            raise MutationError(f"Unknown sprint fields: {unknown}")
        if not changes:
            raise MutationError("No fields provided for update.")
        if "title" in changes:
            value = str(changes["title"] or "").strip()
            if not value:
                raise MutationError("Sprint title cannot be empty.")
            sprint.title = value
        if "goal" in changes:
            value = changes["goal"]
            sprint.goal = str(value).strip() or None if value else None
        if "workflow" in changes:
            if self.store.sprint_place(sprint.id) is not None:
                raise MutationError(
                    f"Sprint {sprint.title!r} has its workflow pinned since it was activated; "
                    "it keeps it."
                )
            project = self.store.get_project(sprint.project_id)
            if project is None:
                raise MutationError(f"Sprint {sprint.title!r} belongs to no project.")
            sprint.named_workflow = self._check_sprint_workflow(project, changes["workflow"])
        if "order_index" in changes:
            try:
                sprint.order_index = int(changes["order_index"])
            except (TypeError, ValueError) as exc:
                raise MutationError("order_index must be an integer.") from exc
        self.store.save_sprint(sprint)
        return sprint

    def move_sprint(self, sprint: Sprint, direction: str) -> Sprint:
        """Move a planned sprint one place earlier (``up``) or later (``down``) in the queue.

        Only planned sprints have an order a person can change: the active one
        is running and finished ones are history. Moving the first one up or
        the last one down changes nothing. The planned sprints are renumbered
        in one transaction, so the queue never shows a half-applied order.
        """

        if direction not in ("up", "down"):
            raise MutationError("direction must be 'up' or 'down'.")
        if sprint.is_backlog:
            raise MutationError("The backlog is not a sprint and has no place in the queue.")
        if sprint.status != "planned":
            raise MutationError(
                f"Sprint '{sprint.title}' is {sprint.status}; only a planned sprint can be moved in the queue."
            )
        everything = self.store.list_sprints(sprint.project_id)
        planned = [entry for entry in everything if entry.status == "planned"]
        position = next(index for index, entry in enumerate(planned) if entry.id == sprint.id)
        target = position - 1 if direction == "up" else position + 1
        if target < 0 or target >= len(planned):
            return sprint
        planned[position], planned[target] = planned[target], planned[position]
        # Planned sprints run after everything that is not planned, so they
        # are numbered after it; this also repairs equal numbers, which
        # swapping two values would leave in place.
        first = max((entry.order_index for entry in everything if entry.status != "planned"), default=-1) + 1
        with self.store.atomic():
            for offset, entry in enumerate(planned):
                if entry.order_index != first + offset:
                    entry.order_index = first + offset
                    self.store.save_sprint(entry)
        return next(entry for entry in planned if entry.id == sprint.id)

    def delete_sprint(self, sprint: Sprint) -> SprintRemoval:
        """Delete a sprint none of whose tasks has run, with its tasks, their records, worktrees and keep-refs.

        Refused, with nothing deleted, when a step has started for one of its
        tasks or a task's merge is recorded: that record is kept for good
        (ADR-0053 decision 5), as when the task itself is deleted.

        The tasks are read, checked, held and deleted in one transaction, which
        has the writers' lock: a step that starts meanwhile is either seen
        here or finds its task gone. The worktrees and keep-refs go after it,
        so a refusal leaves them; failing to remove one is a warning.
        """

        if sprint.is_backlog:
            raise MutationError("The backlog is not a sprint and cannot be deleted.")
        with self._one_transaction():
            tasks = self.store.list_tasks(sprint_id=sprint.id)
            self._refuse_deleting_sprint_that_ran(sprint, tasks)
            for task in tasks:
                self._refuse_if_running(task, "delete")
                # A task an engine has taken and started no run for yet is
                # refused too, and one a worker still runs a step of.
                self._hold_for_change(task, self._read_for_change(task), "delete")
            self.store.delete_sprint(sprint.id)
            self.store.delete_level_block("sprint", sprint.id)
        removed_worktrees: list[str] = []
        warnings: list[str] = []
        for task in tasks:
            removed, wt_warning = self._discard_worktree(task)
            if removed is not None:
                removed_worktrees.append(removed)
            if wt_warning is not None:
                warnings.append(wt_warning)
            frozen_warning = self._forget_frozen(task)
            if frozen_warning is not None:
                warnings.append(frozen_warning)
        return SprintRemoval(
            sprint=sprint,
            removed_worktrees=tuple(removed_worktrees),
            warnings=tuple(warnings),
        )

    def _refuse_deleting_sprint_that_ran(self, sprint: Sprint, tasks: Sequence[Task]) -> None:
        """Refuse to delete a sprint with a task whose record is kept for good, naming those tasks."""

        kept = [task.task_key or task.id for task in tasks if self._why_never_deleted(task) is not None]
        if not kept:
            return
        named = ", ".join(kept[:_NAMED_TASKS])
        if len(kept) > _NAMED_TASKS:
            named += f" and {len(kept) - _NAMED_TASKS} more"
        instead = (
            " Cancel the sprint instead (More, then Cancel sprint, in the dashboard)."
            if "cancelled" in SPRINT_TRANSITIONS.get(sprint.status, ())
            else ""
        )
        raise MutationError(
            f"Sprint {sprint.title!r} is not deleted: a step has started for, or a merge is recorded "
            f"of, {named}, and what ran stays on record.{instead} Only a sprint with no such task is deleted."
        )
