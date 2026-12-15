"""What every service shares (ADR-0032).

A service reads and writes the store (ADR-0002) and holds no process handles.
It returns plain dicts, the same for the HTTP API and the CLI, and raises
the errors in ``errors``, which each surface translates.
"""

from __future__ import annotations

from datetime import datetime, timezone
from collections.abc import Mapping
from typing import Any, Callable

from ..definitions.gate_steps import (
    WorkflowGateSteps,
    resolve_gate_steps,
)
from ..history.blocks import blocked_kind, blocked_kind_counts
from ..domain.models import (
    Event,
    Project,
    Sprint,
    Task,
)
from ..definitions.layers import ProjectDefinitions, project_definitions
from ..domain.actors import person_actor
from ..domain.workflow_instances import WorkflowInstance
from ..domain.people import Person
from ..mutations import Mutations
from ..mutations import authority
from ..mutations.gates import current_gate_version
from ..mutations.questions import pending_question
from ..store import ForemanStore
from .errors import NotFoundError
from .visibility import resolve_task_ref

#: Recorded as the requester on commands queued with nobody signed in and no
#: name given: the surface is the best attribution there is.
DASHBOARD_REQUESTER = "dashboard"


def visible_projects(store: ForemanStore, person: Person | None) -> list[Project]:
    """The projects ``person`` may see (ADR-0050 section 2); every one when nobody is named."""

    projects = store.list_projects()
    if person is None or person.is_administrator:
        return projects
    mine = store.project_roles_of(person.id)
    return [project for project in projects if project.id in mine]


class Service:
    """What every service shares: the store, the clock, and finding a record or refusing."""

    #: The signed-in person a request or a command is made by, set by
    #: ``Services``. ``None`` is the server's own terminal and its tests: every
    #: project is seen and nothing is refused (ADR-0050 section 5).
    person: Person | None = None
    #: True when the request came with a script's token rather than a
    #: person's own sign-in: it decides no gate (ADR-0050 section 4).
    by_script: bool = False

    def __init__(
        self,
        store: ForemanStore,
        *,
        now_factory: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self._now = now_factory or (lambda: datetime.now(timezone.utc))

    def _visible_projects(self) -> list[Project]:
        """The projects the person may see: theirs, or every one for an administrator."""

        return visible_projects(self.store, self.person)

    def _role_in(self, project_id: str) -> str | None:
        """What the person is in a project, for a payload: ``None`` when nobody is signed in."""

        if self.person is None:
            return None
        return authority.role_in(self.store, self.person, project_id)

    def _require_sprint(self, sprint_id: str) -> Sprint:
        """Return a sprint; the backlog is not one (ADR-0021) and is not found."""

        sprint = self.store.get_sprint(sprint_id)
        if sprint is None:
            raise NotFoundError(f"Sprint not found: {sprint_id}")
        if sprint.is_backlog:
            raise NotFoundError(
                f"Sprint not found: {sprint_id} is the project's backlog; "
                f"use /projects/{sprint.project_id}/backlog."
            )
        return sprint

    def _require_project(self, project_id: str) -> Project:
        """Return one project or raise the dashboard's not-found error."""

        project = self.store.get_project(project_id)
        if project is None:
            raise NotFoundError(f"Project not found: {project_id}")
        return project

    def _require_task(self, task_id: str) -> Task:
        task = resolve_task_ref(self.store, task_id, person=self.person)
        if task is None:
            raise NotFoundError(f"Task not found: {task_id}")
        return task

    def _actor(self, requested_by: str | None = None) -> str | None:
        """Who a record names for this request (ADR-0050 section 4).

        The signed-in person, whatever the request says about itself. With
        nobody signed in (the server's terminal, a test), what the caller says.
        """

        if self.person is not None:
            return person_actor(self.person.id)
        return (requested_by or "").strip() or None

    def _requester(self, requested_by: str | None) -> str:
        """Name recorded on a queued command; never blank."""

        return self._actor(requested_by) or DASHBOARD_REQUESTER

    def _mutations(self, requested_by: str | None = None) -> Mutations:
        """Return the shared mutation service, stamped as the dashboard.

        The signed-in person is the actor of what it writes; ``requested_by``
        names one only where nobody is signed in.
        """

        return Mutations(
            self.store,
            via="dashboard",
            actor=self._actor(requested_by),
            now=self._now,
            person=self.person,
            decides_gates=not self.by_script,
        )

    def _gate_steps(
        self,
        task: Task | None,
        definitions: ProjectDefinitions | None = None,
        open_instances: Mapping[str, WorkflowInstance] | None = None,
        project: Project | None = None,
    ) -> WorkflowGateSteps:
        """Resolve the human-gate steps of a task's workflow: the one it started with.

        ``definitions`` and ``open_instances`` (``open_task_instances``) are
        the project's, for a listing that has read them once.
        """

        if definitions is None:
            return resolve_gate_steps(
                self.store, task, open_instances=open_instances, project=project
            )
        return resolve_gate_steps(
            self.store,
            task,
            roles=definitions.roles,
            workflows=definitions.workflows,
            open_instances=open_instances,
            project=project,
        )

    def _project_definitions(self, project: Project | None) -> ProjectDefinitions | None:
        """The project's definitions, or None when they do not load (each task's gates are then unknown)."""

        if project is None:
            return None
        try:
            return project_definitions(self.store, project.id)
        except Exception:  # noqa: BLE001 - a broken definition must not hide tasks
            return None

    def _blocked_kind_counts(self, project: Project) -> dict[str, int]:
        """Dead-letter counts for a project summary, keyed for the API payload."""

        counts = blocked_kind_counts(
            self.store.list_tasks(project_id=project.id, status="blocked"), self.store
        )
        return {
            "blocked_gate": counts["gate"],
            "blocked_question": counts["question"],
            "blocked_engine": counts["engine"],
        }

    def _gate_policy(self, task: Task, gates: WorkflowGateSteps) -> str | None:
        """The policy (``plan_approval`` or ``merge_approval``) of the gate a task waits at.

        ``None`` when the task is not at a human gate, or the gate names no policy.
        """

        if blocked_kind(task, self.store) != "gate":
            return None
        return gates.gate_policies.get(task.workflow_current_step or "")

    def _gate_version(
        self, task: Task, project: Project | None, gates: WorkflowGateSteps
    ) -> dict[str, str | None] | None:
        """The version in front of a person at the gate a task waits at, or ``None``.

        What a page shows the person, and names when they approve: the
        branch's head for a merge, the plan's fingerprint for a plan.
        """

        policy = self._gate_policy(task, gates)
        if project is None or policy is None:
            return None
        version = current_gate_version(
            self.store,
            project,
            task,
            policy,
            plan_steps=gates.gate_sources.get(task.workflow_current_step or ""),
        )
        return version.to_dict() if version.kind else None

    def _pending_question(self, task: Task) -> dict[str, Any] | None:
        """The question the task waits on, as its page shows it, or None.

        The question, its options, the recommendation, the step and the
        agent that asked it, and since when.
        """

        found = pending_question(self.store, task)
        if found is None:
            return None
        run, question = found
        return {
            **question,
            "run_id": run.id,
            "step": run.workflow_step,
            "role_id": run.role_id,
            "asked_at": run.completed_at or run.created_at,
        }

    def _at_human_gate(self, task: Task, gates: WorkflowGateSteps) -> bool:
        """True when a blocked task is waiting for Approve/Deny rather than a fix."""

        return blocked_kind(task, self.store) == "gate"

    @staticmethod
    def _serialize_event(event: Event) -> dict[str, Any]:
        return {
            "id": event.id,
            "task_id": event.task_id,
            "sprint_id": event.sprint_id,
            "finding_id": event.finding_id,
            "project_id": event.project_id,
            "event_type": event.event_type,
            "timestamp": event.timestamp,
            "role_id": event.role_id,
            "payload": event.payload,
        }
