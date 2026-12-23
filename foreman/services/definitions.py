"""Roles and workflows as a person reads and edits them (ADR-0024).
"""

from __future__ import annotations

from typing import Any

from ..definitions.layers import (
    DefinitionError,
    project_definitions,
    workspace_definitions,
)
from ..definitions.roles import RoleLoadError
from ..definitions.task_workflow import TaskWorkflowError, open_task_instances, task_workflow
from ..definitions.sprint_workflow import SprintWorkflowError, sprint_workflow
from ..definitions.workflows import WorkflowLoadError
from ..domain.settings import (
    settings_of,
)
from ..domain.timeline import RunOnRecord, build_sprint_visits
from ..mutations import authority
from .base import Service
from .definition_forms import (
    describe_project_definitions,
    reset_from_dashboard,
    save_from_dashboard,
)
from .errors import (
    ActionFailedError,
    InvalidRequestError,
    NotFoundError,
)
from .workflow_reads import describe_workflow


def _serialize_role(role: "Any") -> dict[str, Any]:
    """Serialize one RoleDefinition to a JSON-friendly dict."""

    return {
        "id": role.id,
        "name": role.name,
        "description": role.description,
        "backend": role.agent.backend,
        "model": role.agent.model,
        "model_ladder": list(role.agent.model_ladder),
        "escalate_after": role.agent.escalate_after,
        "write_scope": list(role.write_scope) if isinstance(role.write_scope, tuple) else role.write_scope,
        "permission_mode": role.agent.permission_mode,
        "session_persistence": role.agent.session_persistence,
        "timeout_minutes": role.completion.timeout_minutes,
        "max_cost_usd": role.completion.max_cost_usd,
        "source_path": str(role.source_path),
    }


class DefinitionService(Service):
    """Roles and workflows: the catalogue, a project's own, saving and resetting them."""

    def workflow_catalogue(
        self, project_id: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Every role and workflow definition, as ``(roles, workflows)``.

        With a project, the ones that project runs with: the shipped
        definitions with the project's own over them (ADR-0024).
        """

        try:
            definitions = project_definitions(self.store, project_id)
        except (RoleLoadError, WorkflowLoadError) as exc:
            raise InvalidRequestError(f"The workflow could not be loaded: {exc}") from exc
        return definitions.roles, definitions.workflows

    def get_project_workflow(self, project_id: str) -> dict[str, Any]:
        """The project's workflow: steps, transitions, roles and what finishing requires."""

        project = self._require_project(project_id)
        roles, workflows = self.workflow_catalogue(project_id)
        workflow = workflows.get(project.workflow_id)
        if workflow is None:
            raise NotFoundError(f"Workflow not found: {project.workflow_id}")
        described = describe_workflow(workflow, roles)
        return {
            **described,
            # Whether the engine holds a merge to these requirements.
            "requirements_enforced": settings_of(project).completion_guard_enabled,
            # The tasks not ended that started with another version of it, and keep that one.
            "tasks_on_other_versions": sum(
                instance.workflow_id == workflow.id and instance.definition_digest != described["digest"]
                for instance in open_task_instances(self.store, project_id).values()
            ),
        }

    def get_task_workflow(self, task_id: str) -> dict[str, Any]:
        """The workflow a task runs through, as it started with it; the one chosen now when it has not started.

        ``instance`` is null for a task no step has started for. ``workflow``
        has the fields of the project's.
        """

        task = self._require_task(task_id)
        project = self._require_project(task.project_id)
        roles, workflows = self.workflow_catalogue(task.project_id)
        try:
            workflow = task_workflow(self.store, task, roles=roles, workflows=workflows, project=project)
        except (TaskWorkflowError, WorkflowLoadError) as exc:
            raise InvalidRequestError(f"The workflow of this task could not be loaded: {exc}") from exc
        if workflow is None:
            raise NotFoundError("The workflow of this task is not among the project's.")
        instance = self.store.workflow_instance("task", task.id)
        return {
            "task": {"id": task.id, "task_key": task.task_key, "title": task.title, "status": task.status},
            "instance": instance.as_dict() if instance is not None else None,
            "workflow": {
                **describe_workflow(workflow, roles),
                "requirements_enforced": settings_of(project).completion_guard_enabled,
            },
        }

    def get_sprint_workflow(self, sprint_id: str) -> dict[str, Any]:
        """The workflow a sprint runs through, where the sprint is in it, and its visits so far.

        The definition is the one pinned when the sprint was activated, else
        the one that would be pinned now (``instance`` null, no visits).
        ``entries`` are in the shape of a task's timeline (``domain/timeline.py``
        ``build_sprint_visits``).
        """

        sprint = self._require_sprint(sprint_id)
        project = self._require_project(sprint.project_id)
        roles, workflows = self.workflow_catalogue(sprint.project_id)
        try:
            workflow = sprint_workflow(self.store, sprint, roles=roles, workflows=workflows, project=project)
        except (SprintWorkflowError, WorkflowLoadError) as exc:
            raise InvalidRequestError(f"The workflow of this sprint could not be loaded: {exc}") from exc
        if workflow is None:
            raise NotFoundError("The workflow of this sprint is not among the project's.")
        place = self.store.sprint_place(sprint.id)
        entries: list[dict[str, Any]] = []
        if place is not None:
            moves = self.store.transitions(sprint.id, owner_kind="sprint")
            facts = self.store.facts(sprint.id, owner_kind="sprint")
            run_ids = [run.id for run in self.store.list_runs(instance_id=place.instance.id)]
            run_ids += [record.run_id for record in [*moves, *facts] if record.run_id]
            entries = build_sprint_visits(
                instance=place.instance.as_dict(),
                transitions=moves,
                facts=facts,
                # A sprint's runs have no task: they are read by their ids.
                runs=[RunOnRecord.of(row) for row in self.store.runs_on_record("", run_ids)],
                revoked=self.store.revoked_overrides(sprint.id, owner_kind="sprint"),
            )
        return {
            "sprint": {"id": sprint.id, "title": sprint.title, "status": sprint.status},
            "instance": place.instance.as_dict() if place is not None else None,
            "step": place.workflow_current_step if place is not None else None,
            "visits": dict(place.step_visit_numbers) if place is not None else {},
            "workflow": describe_workflow(workflow, roles),
            "entries": entries,
        }

    def list_workflows(self) -> dict[str, Any]:
        """Every workflow a project can use, each described as a project's is."""

        roles, workflows = self.workflow_catalogue()
        return {"workflows": [describe_workflow(wf, roles) for wf in workflows.values()]}

    def list_roles(self) -> dict[str, Any]:
        """Return all available role definitions."""

        try:
            roles = workspace_definitions(self.store).roles
        except (RoleLoadError, WorkflowLoadError) as exc:
            raise ActionFailedError(f"Failed to load roles: {exc}") from exc
        return {"roles": [_serialize_role(role) for role in roles.values()]}

    def get_project_definitions(self, project_id: str | None) -> dict[str, Any]:
        """The roles and workflows a project runs with, as the editor shows them.

        ``None`` is the workspace: the defaults every project starts from.
        """

        if project_id is not None:
            self._require_project(project_id)
        try:
            return describe_project_definitions(self.store, project_id)
        except (RoleLoadError, WorkflowLoadError) as exc:
            raise InvalidRequestError(f"The definitions do not load: {exc}") from exc

    def _require_may_define(self, project_id: str | None) -> None:
        """Roles and workflows are settings (ADR-0050 section 2): a project's
        are an owner's to change, the workspace's an administrator's."""

        authority.require(
            self.store,
            self.person,
            project_id,
            authority.OWNER if project_id is not None else authority.ADMINISTRATOR,
            to="change roles and workflows",
        )

    def save_project_definition(
        self,
        project_id: str | None,
        kind: str,
        definition_id: str,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        """Save one role or workflow, for a project or the workspace, from the editor."""

        if project_id is not None:
            self._require_project(project_id)
        self._require_may_define(project_id)
        changed_by = self._actor(str(body.get("requested_by") or "")) or "dashboard"
        try:
            save_from_dashboard(
                self.store, project_id, kind, definition_id, body, changed_by=changed_by
            )
        except DefinitionError as exc:
            raise InvalidRequestError(str(exc), field=exc.field) from exc
        return self.get_project_definitions(project_id)

    def reset_project_definition(
        self, project_id: str | None, kind: str, definition_id: str, *, requested_by: str | None = None
    ) -> dict[str, Any]:
        """Drop a scope's own role or workflow; the id goes back to the layer below."""

        if project_id is not None:
            self._require_project(project_id)
        self._require_may_define(project_id)
        try:
            reset_from_dashboard(
                self.store, project_id, kind, definition_id, changed_by=self._actor(requested_by) or "dashboard"
            )
        except DefinitionError as exc:
            raise InvalidRequestError(str(exc), field=exc.field) from exc
        return self.get_project_definitions(project_id)
