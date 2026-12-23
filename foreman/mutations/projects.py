"""A project's record: registering it, and changing its fields and settings.

``foreman init`` and the dashboard's New project both register a project
here, and ``foreman config`` and the dashboard's settings both change one
here, so a setting is checked the same way whichever surface sets it.

Settings that decide what runs on the host (ADR-0017) are changed only where
the caller says the person is at a terminal (``host_level=True``). A surface
reached over a network refuses them, and the refusal names them
(``HostLevelSettingError``) so the surface can say where to change them.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Any

from ..definitions.layers import project_definitions
from ..definitions.workflow_choice import (
    label_step_errors,
    label_steps_nowhere,
    rule_errors,
    sprint_workflow_error,
    workflow_use_errors,
)
from ..definitions.roles import RoleLoadError
from ..definitions.workflows import WorkflowLoadError
from ..domain.actors import person_actor
from ..domain.models import AUTONOMY_LEVELS, Project
from ..domain.people import ProjectMember
from ..domain.settings import (
    HOST_LEVEL_SETTINGS,
    ProjectSettings,
    SettingsError,
    changed_host_level_settings,
    parallel_tasks_error,
)
from ..repo.scaffold import generate_project_id, new_project_settings
from .base import MutationBase, MutationError
from .gates import gate_waits

#: A project's own fields a person may change, besides its settings.
PROJECT_EDIT_FIELDS: tuple[str, ...] = ("workflow_id", "default_branch", "spec_path", "autonomy_level")


class SettingError(MutationError):
    """A setting's value is not valid.

    ``field`` names the setting when the refusal is about one; ``detail`` is
    the reason without the "Invalid settings" preface, for a surface that
    words it itself.
    """

    def __init__(self, message: str, *, field: str | None = None, detail: str | None = None) -> None:
        super().__init__(message)
        self.field = field
        self.detail = detail if detail is not None else message


class HostLevelSettingError(MutationError):
    """Host-level settings were sent from where they cannot be changed (ADR-0017)."""

    def __init__(self, project_id: str, settings: Sequence[str]) -> None:
        super().__init__(f"{', '.join(settings)} can be changed only at a terminal.")
        self.project_id = project_id
        self.settings = tuple(settings)


def allocate_project_id(store: Any, name: str, repo_path: str) -> str:
    """A readable id for a new project, numbered when already taken."""

    base_id = generate_project_id(name, repo_path)
    candidate = base_id
    suffix = 2
    while store.get_project(candidate) is not None:
        candidate = f"{base_id}-{suffix}"
        suffix += 1
    return candidate


class ProjectMutations(MutationBase):
    """Registering a project, and changing its fields and settings."""

    def register_project(
        self,
        *,
        name: str,
        repo_path: str,
        workflow_id: str,
        settings: Mapping[str, Any] | None = None,
        spec_path: str | None = None,
        methodology: str | None = None,
        default_branch: str | None = None,
    ) -> Project:
        """Register a new project; its settings default to a new project's (ADR-0017)."""

        clean_name = (name or "").strip()
        if not clean_name:
            raise MutationError("Project name cannot be empty.")
        clean_path = (repo_path or "").strip()
        if not clean_path:
            raise MutationError("Repo path cannot be empty.")
        clean_workflow = (workflow_id or "").strip()
        if not clean_workflow:
            raise MutationError("Workflow ID cannot be empty.")
        optional = {
            key: value
            for key, value in (
                ("spec_path", spec_path),
                ("methodology", methodology),
                ("default_branch", default_branch),
            )
            if value is not None
        }
        now = self._now().isoformat()
        project = Project(
            id=allocate_project_id(self.store, clean_name, clean_path),
            name=clean_name,
            repo_path=clean_path,
            workflow_id=clean_workflow,
            settings=dict(settings) if settings is not None else new_project_settings(),
            created_at=now,
            updated_at=now,
            **optional,
        )
        with self._one_transaction():
            self.store.save_project(project)
            # Whoever creates a project owns it (ADR-0050 section 2). Made at
            # the server's terminal, where nobody is signed in yet (section
            # 5), it is the first administrator's.
            owner = self.person or self.store.first_active_administrator()
            if owner is not None:
                self.store.set_project_member(
                    ProjectMember(
                        project_id=project.id,
                        person_id=owner.id,
                        role="owner",
                        added_by=person_actor(self.person.id) if self.person else (self.actor or ""),
                        added_at=now,
                    )
                )
        return project

    def reregister_project(
        self,
        project: Project,
        *,
        name: str,
        spec_path: str,
        methodology: str,
        workflow_id: str,
        default_branch: str,
        settings: Mapping[str, Any],
    ) -> Project:
        """Register an existing project again (``foreman init`` on its folder)."""

        project.name = name
        project.spec_path = spec_path
        project.methodology = methodology
        project.workflow_id = workflow_id
        project.default_branch = default_branch
        project.settings = dict(settings)
        project.updated_at = self._now().isoformat()
        self.store.save_project(project)
        return project

    def change_project(
        self,
        project: Project,
        *,
        fields: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
        host_level: bool,
    ) -> Project:
        """Change a project's fields and settings, all checked before any is written.

        ``fields`` names ``PROJECT_EDIT_FIELDS``. ``settings`` are merged over
        the project's own. ``host_level`` is true only for a person at a
        terminal; otherwise a change to a host-level setting is refused.
        """

        fields = dict(fields or {})
        unknown = sorted(set(fields) - set(PROJECT_EDIT_FIELDS))
        if unknown:
            raise MutationError(f"Unknown setting: {unknown[0]}")

        # A project's own field is never a setting. `foreman config --set
        # workflow_id=...` once stored it as one, shown and never used; any
        # change drops such a key.
        merged = {
            key: value
            for key, value in project.settings.items()
            if key not in PROJECT_EDIT_FIELDS
        }
        if settings is not None:
            if not isinstance(settings, Mapping):
                raise SettingError("Settings must be a JSON object.")
            if not host_level:
                blocked = changed_host_level_settings(project.settings, settings)
                if blocked:
                    raise HostLevelSettingError(project.id, blocked)
            merged.update(
                {
                    key: value
                    for key, value in settings.items()
                    if key not in PROJECT_EDIT_FIELDS
                    and (host_level or key not in HOST_LEVEL_SETTINGS)
                }
            )
            # Each key is checked alone first, so the refusal names the setting
            # it is about and a client can show it beside that field.
            for key, value in settings.items():
                try:
                    ProjectSettings.from_raw({key: value})
                except SettingsError as exc:
                    raise SettingError(str(exc), field=key) from exc
            try:
                checked = ProjectSettings.from_raw(merged)
            except SettingsError as exc:
                raise SettingError(f"Invalid settings: {exc}", detail=str(exc)) from exc
            # Every running task keeps its worktree: the cap on trees must
            # leave room for one more (ADR-0051 decision 1).
            refused = parallel_tasks_error(checked)
            if refused is not None:
                field = "parallel_tasks" if "parallel_tasks" in settings else "max_live_worktrees"
                raise SettingError(f"Invalid settings: {refused}", field=field, detail=refused)

        if "workflow_id" in fields:
            workflow_id = str(fields["workflow_id"])
            try:
                workflows = project_definitions(self.store, project.id).workflows
            except (RoleLoadError, WorkflowLoadError) as exc:
                raise MutationError(f"The workflow could not be loaded: {exc}") from exc
            if workflow_id not in workflows:
                raise SettingError(f"There is no workflow {workflow_id!r}.", field="workflow_id")
        # The workflow's routes may only name the labels and path groups this
        # project names: checked when either changes, not only the workflow
        # (sprint 69 review: removing a label a route named stopped the
        # project's engine).
        route_fields = {
            "labels",
            "path_groups",
            # What a step needs, and where it may take a worker's resource
            # (ADR-0051 decision 9).
            "label_needs",
            "steps_run_on",
            "tests_run_on",
            "worker_labels",
        } & set(settings or {})
        if "workflow_id" in fields or route_fields or "workflow_rules" in (settings or {}):
            workflow_id = str(fields.get("workflow_id") or project.workflow_id or "")
            try:
                workflows = project_definitions(self.store, project.id).workflows
            except (RoleLoadError, WorkflowLoadError) as exc:
                raise MutationError(f"The workflow could not be loaded: {exc}") from exc
            named = ProjectSettings.from_raw(merged)
            # The rules name labels the project names and workflows it can use
            # (ADR-0053 decision 1), checked when the rules change and when
            # what they read does.
            if "workflow_rules" in (settings or {}) or route_fields:
                refused = rule_errors(self.store, project, named, workflows)
                if refused:
                    field = (
                        "workflow_rules"
                        if "workflow_rules" in (settings or {})
                        else sorted(route_fields)[0]
                    )
                    raise SettingError(
                        f"Invalid settings: {' '.join(refused)}", field=field, detail=" ".join(refused)
                    )
            # The project's workflow, and when what routes read changes, the
            # workflows its tasks that have not started name (ADR-0053).
            # Saving the rules alone changes nothing of what the project's own
            # needs, so it is not what refuses them.
            to_check: dict[str, list[str]] = (
                {workflow_id: ["the project"]} if "workflow_id" in fields or route_fields else {}
            )
            if route_fields:
                for used_id, tasks in self.store.workflows_named_by_waiting_tasks(project.id).items():
                    to_check.setdefault(used_id, []).extend(f"task {name}" for name in tasks)
            for used_id, users in to_check.items():
                chosen = workflows.get(used_id)
                if chosen is None:
                    continue  # the project's is refused above when it is set
                unnamed = workflow_use_errors(self.store, project, chosen, named)
                if unnamed:
                    field = "workflow_id" if "workflow_id" in fields else sorted(route_fields)[0]
                    whose = "" if users == ["the project"] else f" (named by {', '.join(users)})"
                    raise SettingError(
                        f"Workflow {used_id!r} cannot be used by this project{whose}: "
                        f"{' '.join(unnamed)}",
                        field=field,
                    )
            # A label's needs name a step of some workflow the project's
            # tasks may run through: its own, a rule's or a waiting task's.
            try:
                already = label_steps_nowhere(
                    self.store, project, ProjectSettings.from_raw(project.settings), workflows
                )
            except SettingsError:
                already = []  # what is stored is not valid; this change corrects it
            changed = dataclasses.replace(project, workflow_id=workflow_id)
            nowhere = label_step_errors(self.store, changed, named, workflows, already=already)
            if nowhere:
                field = next(
                    key
                    for key in ("label_needs", "workflow_rules", "workflow_id", *sorted(route_fields))
                    if key in (settings or {}) or key in fields
                )
                raise SettingError(
                    f"Invalid settings: {' '.join(nowhere)}", field=field, detail=" ".join(nowhere)
                )
        if "sprint_workflow" in (settings or {}):
            # The workflow the project's sprints run through: a sprint's
            # (ADR-0053 decision 1), among the project's definitions. A
            # sprint already active keeps the one it started with.
            try:
                workflows = project_definitions(self.store, project.id).workflows
            except (RoleLoadError, WorkflowLoadError) as exc:
                raise MutationError(f"The workflow could not be loaded: {exc}") from exc
            named = ProjectSettings.from_raw(merged)
            refused_sprint = sprint_workflow_error(
                self.store, project, named.sprint_workflow, workflows, named
            )
            if refused_sprint is not None:
                raise SettingError(f"Invalid settings: {refused_sprint}", field="sprint_workflow")
        if "autonomy_level" in fields:
            value = str(fields["autonomy_level"])
            if value not in AUTONOMY_LEVELS:
                raise SettingError(
                    f"Invalid autonomy_level: '{value}'. "
                    f"Expected one of: {', '.join(AUTONOMY_LEVELS)}."
                )

        project.settings = merged
        for key in PROJECT_EDIT_FIELDS:
            if key in fields:
                setattr(project, key, str(fields[key]))
        project.updated_at = self._now().isoformat()
        self.store.save_project(project)
        self._release_gates_policy_decides(project)
        return project

    def _release_gates_policy_decides(self, project: Project) -> list[str]:
        """Let go the tasks waiting at a gate that the project's policy now decides (FOR-F6).

        A task paused at a ``merge_approval`` gate under ``human`` stayed
        paused after the setting became ``auto``: the policy is read only
        when the engine enters the gate. Each such task goes back to the
        engine at the same gate step, which it runs again and decides by the
        policy, recording the decision against the version then at the gate
        as any automatic approval is. The visit that paused gives its count
        back, as a question's does: it decided nothing. A task whose own
        override or type rule still says ``human`` keeps waiting.

        Returns the ids of the tasks let go.
        """

        released: list[str] = []
        for wait in gate_waits(self.store, project):
            if not wait.policy_allows:
                continue
            task = wait.task
            reason = task.blocked_reason
            counts = dict(task.step_visit_counts)
            if counts.get(wait.step, 0) > 0:
                counts[wait.step] -= 1
            # Only a task that still waits as it was read is let go: one a
            # person decided, cancelled or deleted meanwhile stays as it is.
            if not self.store.release_gate_wait(
                task.id,
                step=wait.step,
                blocked_reason=reason,
                step_visit_counts=counts,
                released_by=f"{wait.policy}={wait.decision.value}" if wait.decision else wait.policy,
            ):
                continue
            fresh = self.store.get_task(task.id) or task
            self._audit(
                fresh,
                "human.gate_released",
                step="gate",
                gate=wait.step,
                policy=wait.policy,
                value=wait.decision.value if wait.decision else None,
                source=wait.decision.source if wait.decision else None,
                reason=reason,
            )
            released.append(task.id)
        return released
