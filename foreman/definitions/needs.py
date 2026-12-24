"""What a workflow step needs, and whether a project may use it (ADR-0051 decision 9).

A workflow step names the resources it needs (``needs``, in the workflow's
TOML), and a project's ``label_needs`` setting adds to that for a task that
carries a label. The names are a project's: its own resources first, then
the server's it uses (``foreman resource use``), then those of the workers
that may serve it. Where a name is a worker's, every worker that has it is
a choice, and taking it picks the worker that runs the step.

A workflow is checked against a project wherever it is loaded for one: when
the project's engine starts on it, when it is saved, when the project
changes its workflow or its labels' needs, and when a resource it names is
removed from the project's use (there, the workflow each started task pinned
counts too, for the steps still ahead of the task). A name the project may
not use refuses it, saying which step and what to do. A resource an agent
reported is not one a step may name until an owner confirms it (ADR
agents-report-resources).

A project's tasks may run through several workflows (its own, its rules',
the one a task names; ADR-0053 decision 1), so ``label_needs`` is read
against each for the steps that workflow has. A step none of them has is
refused where the settings are saved
(``workflow_choice.label_step_errors``), not where a workflow is loaded. A
sprint's workflow takes no label's needs: a sprint carries no labels.

The merge step needs the project's merge whatever its workflow says: every
project has that resource (ADR-0051 decision 4), so it is never refused.
An agent step needs its backend's cap, the server's ``steps.<backend>``,
when the operator has set one (``max_parallel_steps``, ADR-0051 decision
6); no workflow names it and no project uses it by name.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from ..domain.models import Project, Task
from ..domain.resources import (
    DECIDED_BY_FOREMAN,
    MERGE_RESOURCE,
    MERGE_ROLE,
    PLACE_PROJECT,
    PLACE_WORKER,
    Resource,
    backend_steps_resource_id,
)
from ..domain.settings import ProjectSettings
from ..store import ForemanStore
from .workflows import WorkflowDefinition, WorkflowStep

#: The built-in steps that may be sent to a worker: the tests (``tests_run_on``)
#: and a command step (``steps_run_on``, as an agent's step).
_BUILTINS_ON_A_WORKER = frozenset({"_builtin:run_tests", "_builtin:command"})


@dataclass(frozen=True, slots=True)
class UsableResources:
    """The resources a project's steps may name, by name."""

    #: The project's own and the server's it uses: one resource a name.
    single: Mapping[str, Resource]
    #: The workers' (of the workers that may serve it): each worker's of a name.
    of_workers: Mapping[str, tuple[Resource, ...]]
    #: Names of the project's an agent reported and nobody has confirmed: no step may name them.
    unconfirmed: frozenset[str] = frozenset()

    def knows(self, name: str) -> bool:
        return name in self.single or name in self.of_workers


@dataclass(frozen=True, slots=True)
class StepPlans:
    """A step's needs as the sets of resources that would do, in the order they are tried.

    Without a worker's resource there is one plan. With one, there is a plan
    for each worker that has every worker's resource the step names, the
    task's own worker first.
    """

    needs: tuple[str, ...]
    plans: tuple[tuple[str, ...], ...]
    #: The resource each id is, for what is said of a wait.
    resources: Mapping[str, Resource]
    #: Names the project may not use (since its workflow was loaded).
    unknown: tuple[str, ...] = ()

    @property
    def holds_anything(self) -> bool:
        return any(self.plans)


def usable_resources(store: ForemanStore, project: Project, settings: ProjectSettings) -> UsableResources:
    """What the project may name: its own, the server's it uses, its workers'."""

    single: dict[str, Resource] = {}
    for resource in store.server_resources_of_project(project.id):
        single[resource.name] = resource
    unconfirmed: set[str] = set()
    for resource in store.list_resources(project_id=project.id):
        if resource.waits_confirmation:
            unconfirmed.add(resource.name)
            continue
        # A project's own is the one its name means.
        single[resource.name] = resource
    workers = {
        worker.id: worker
        for worker in store.list_workers()
        if not worker.is_revoked and worker.may_serve(project.id, settings.worker_labels)
    }
    of_workers: dict[str, list[Resource]] = {}
    for resource in store.list_resources(place=PLACE_WORKER):
        if resource.worker_id in workers and resource.name not in single:
            of_workers.setdefault(resource.name, []).append(resource)
    return UsableResources(
        single=single,
        of_workers={name: tuple(found) for name, found in of_workers.items()},
        unconfirmed=frozenset(unconfirmed),
    )


def step_needs(step: WorkflowStep, labels: Iterable[str], settings: ProjectSettings) -> tuple[str, ...]:
    """The resources a task's step needs: the step's own, then what its labels add."""

    names = list(step.needs)
    for label in labels:
        for name in settings.label_needs.get(label, {}).get(step.id, ()):
            if name not in names:
                names.append(name)
    return tuple(names)


def task_step_needs(
    step: WorkflowStep, task: Task, settings: ProjectSettings
) -> tuple[str, ...]:
    """What a task's step needs: the step's own, its labels', and a merge step's merge."""

    names = step_needs(step, task.labels or [], settings)
    if step.role == MERGE_ROLE and MERGE_RESOURCE not in names:
        names = (MERGE_RESOURCE, *names)
    return names


def unconfirmed_words(project_id: str, name: str) -> str:
    """Why a resource an agent reported cannot be used yet, and what an owner does."""

    return (
        "which an agent reported and nobody has confirmed: an owner confirms it with "
        f"`foreman resource confirm {name} --project {project_id}`"
    )


def _where(project: Project) -> str:
    return (
        f"neither project {project.id}'s own resource, nor a server's resource it uses "
        f"(`foreman resource use <name> --project {project.id}`), nor a resource of a "
        "worker that may serve it"
    )


def _step_errors(
    project: Project,
    settings: ProjectSettings,
    step: WorkflowStep,
    names: Sequence[str],
    usable: UsableResources,
    *,
    said: str,
) -> list[str]:
    errors: list[str] = []
    worker_names: list[str] = []
    for name in names:
        if name in usable.single:
            continue
        if name in usable.of_workers:
            worker_names.append(name)
            continue
        if name in usable.unconfirmed:
            errors.append(f"{said} needs {name!r}, {unconfirmed_words(project.id, name)}.")
            continue
        errors.append(f"{said} needs {name!r}, which is {_where(project)}.")
    if not worker_names:
        return errors
    listed = ", ".join(repr(name) for name in worker_names)
    if step.role.startswith("_builtin:"):
        if step.role not in _BUILTINS_ON_A_WORKER:
            return errors + [
                f"{said} needs {listed}, a worker's; step {step.id!r} runs on the server "
                f"({step.role}), so no worker can run it."
            ]
        if step.role == "_builtin:run_tests" and settings.tests_run_on != "worker":
            return errors + [
                f"{said} needs {listed}, a worker's, but the project's tests run on the "
                "server (tests_run_on); set tests_run_on=worker or name another resource."
            ]
        # A command step runs where the project's steps run, as an agent's does.
        if step.role != "_builtin:run_tests" and settings.steps_run_on != "worker":
            return errors + [
                f"{said} needs {listed}, a worker's, but the project's steps run on the "
                "server (steps_run_on); set steps_run_on=worker or name another resource."
            ]
    elif settings.steps_run_on != "worker":
        return errors + [
            f"{said} needs {listed}, a worker's, but the project's steps run on the "
            "server (steps_run_on); set steps_run_on=worker or name another resource."
        ]
    if not _workers_with_all(usable, worker_names):
        errors.append(f"{said} needs {listed}: no one worker that may serve the project has all of them.")
    return errors


def _workers_with_all(usable: UsableResources, worker_names: Sequence[str]) -> list[str]:
    """The workers that have every one of ``worker_names``, by id, in name order of their resources."""

    candidates: list[str] | None = None
    for name in worker_names:
        having = [resource.worker_id or "" for resource in usable.of_workers.get(name, ())]
        candidates = having if candidates is None else [w for w in candidates if w in having]
    return candidates or []


def workflow_need_errors(
    store: ForemanStore,
    project: Project,
    workflow: WorkflowDefinition,
    settings: ProjectSettings,
    *,
    usable: UsableResources | None = None,
) -> list[str]:
    """What the workflow's steps, and the project's ``label_needs``, name that the project may not use.

    A label's needs at a step this workflow does not have say nothing about
    it: another of the project's workflows may have the step
    (``workflow_choice.label_step_errors``).
    """

    asked = any(step.needs for step in workflow.steps) or bool(settings.label_needs)
    if not asked:
        return []
    usable = usable or usable_resources(store, project, settings)
    errors: list[str] = []
    for step in workflow.steps:
        if step.needs:
            errors.extend(
                _step_errors(project, settings, step, step.needs, usable, said=f"Step {step.id!r}")
            )
    for label, by_step in settings.label_needs.items():
        if label not in settings.labels:
            errors.append(
                f"label_needs names the label {label!r}, which project {project.id} does not "
                "name (its labels setting)."
            )
            continue
        for step_id, names in by_step.items():
            step = None if workflow.is_sprint_workflow else workflow.get_step(step_id)
            if step is None:
                continue
            said = f"Step {step_id!r}, for a task labelled {label!r},"
            if step.role == "_builtin:human_gate":
                errors.append(f"{said} is a human gate: it holds nothing, so it takes no needs.")
                continue
            combined = list(step.needs) + [name for name in names if name not in step.needs]
            # The step's own names were checked above: say only what the label adds.
            errors.extend(
                error
                for error in _step_errors(project, settings, step, combined, usable, said=said)
                if any(repr(name) in error for name in names)
            )
    return errors


def projects_needing(
    store: ForemanStore,
    resource: Resource,
    workflows_of: Callable[[Project, ProjectSettings], Iterable[tuple[WorkflowDefinition, Sequence[str]]]],
) -> dict[str, list[str]]:
    """The projects whose steps need ``resource``, each with what needs it (to refuse its removal).

    ``workflows_of`` gives the workflows a project's next tasks and sprints
    may run through, each with what names it. A project's ``label_needs``
    count whichever workflow has their step.
    """

    found: dict[str, list[str]] = {}
    for project in store.list_projects():
        if resource.place == PLACE_PROJECT and resource.project_id != project.id:
            continue
        try:
            settings = ProjectSettings.from_raw(project.settings or {})
        except ValueError:
            continue
        needing: list[str] = []
        for workflow, users in workflows_of(project, settings):
            steps = [repr(step.id) for step in workflow.steps if resource.name in step.needs]
            if steps:
                needing.append(
                    f"workflow {workflow.id!r} at step {', '.join(steps)} (used by {', '.join(users)})"
                )
        for label, by_step in settings.label_needs.items():
            steps = [repr(step_id) for step_id, names in by_step.items() if resource.name in names]
            if steps:
                needing.append(f"label_needs[{label!r}] at step {', '.join(steps)}")
        if needing:
            found[project.id] = needing
    return found


def started_tasks_needing(
    store: ForemanStore,
    resource: Resource,
    tasks_of: Callable[[Project], Iterable[tuple[Task, str, Sequence[WorkflowStep]]]],
) -> dict[str, list[str]]:
    """The projects with a started task that still needs ``resource``, each with the tasks and their steps.

    ``tasks_of`` gives a project's unfinished tasks that have started, each
    with its workflow's id and the steps still ahead of it. What the task's
    labels add counts. A worker's resource is needed when no other worker
    would do for the step.
    """

    found: dict[str, list[str]] = {}
    for project in store.list_projects():
        if resource.place == PLACE_PROJECT and resource.project_id != project.id:
            continue
        try:
            settings = ProjectSettings.from_raw(project.settings or {})
        except ValueError:
            continue
        usable = usable_resources(store, project, settings) if resource.place == PLACE_WORKER else None
        needing: list[str] = []
        for task, workflow_id, steps in tasks_of(project):
            at: list[str] = []
            for step in steps:
                names = step_needs(step, task.labels or [], settings)
                if resource.name not in names:
                    continue
                if usable is not None:
                    of_workers = [name for name in names if name in usable.of_workers]
                    if (
                        resource.name not in of_workers
                        or _workers_with_all(usable, of_workers) != [resource.worker_id]
                    ):
                        continue
                words = repr(step.id)
                if resource.name not in step.needs:
                    adding = [
                        repr(label)
                        for label in task.labels or []
                        if resource.name in settings.label_needs.get(label, {}).get(step.id, ())
                    ]
                    words += f" (its label {', '.join(adding)})"
                at.append(words)
            if at:
                needing.append(
                    f"task {task.task_key or task.id} at step {', '.join(at)} of the workflow it "
                    f"started with, {workflow_id!r}"
                )
        if needing:
            found[project.id] = needing
    return found


def plans_for_step(
    store: ForemanStore,
    project: Project,
    task: Task | None,
    step: WorkflowStep,
    settings: ProjectSettings,
    *,
    backend: str | None = None,
) -> StepPlans:
    """The sets of resources that would do for a task's or sprint's step, in the order to try them.

    Only what is held is in a plan: the resources Foreman counts, and a
    worker's (whose lease says which worker runs the step). The project's or
    the server's that nobody, or a manager outside, decides are only
    recorded: a step uses them without a hold.

    ``backend`` is the backend of an agent step (its role's): where the
    server caps that backend's steps, the cap is in every plan. For a
    sprint's step (``task`` is None), only ``step.needs`` apply.
    """

    names = task_step_needs(step, task, settings) if task is not None else tuple(step.needs)
    resources: dict[str, Resource] = {}
    base: list[str] = []
    cap = _backend_cap(store, backend) if backend and not step.role.startswith("_builtin:") else None
    if cap is not None:
        base.append(cap.id)
        resources[cap.id] = cap
        names = (*names, cap.name)
    if not names:
        return StepPlans(needs=(), plans=((),), resources={})
    usable = usable_resources(store, project, settings)
    worker_names: list[str] = []
    unknown: list[str] = []
    for name in names:
        if cap is not None and name == cap.name:
            continue
        single = usable.single.get(name)
        if single is not None:
            if single.decided_by == DECIDED_BY_FOREMAN:
                base.append(single.id)
                resources[single.id] = single
        elif name in usable.of_workers:
            worker_names.append(name)
        else:
            unknown.append(name)
    if not worker_names:
        return StepPlans(
            needs=names, plans=(tuple(sorted(base)),), resources=resources, unknown=tuple(unknown)
        )
    workers = _workers_with_all(usable, worker_names)
    own_worker = store.last_worker_of_task(task.id) if task is not None else None
    if own_worker in workers:
        workers = [own_worker, *[w for w in workers if w != own_worker]]
    plans: list[tuple[str, ...]] = []
    for worker_id in workers:
        plan = list(base)
        for name in worker_names:
            resource = next(r for r in usable.of_workers[name] if r.worker_id == worker_id)
            plan.append(resource.id)
            resources[resource.id] = resource
        plans.append(tuple(sorted(plan)))
    if not plans:
        unknown.extend(worker_names)
        plans.append(tuple(sorted(base)))
    return StepPlans(needs=names, plans=tuple(plans), resources=resources, unknown=tuple(unknown))



def _backend_cap(store: ForemanStore, backend: str) -> Resource | None:
    """The server's resource that caps ``backend``'s steps, when one is set and counted."""

    resource = store.get_resource(backend_steps_resource_id(backend))
    if resource is None or resource.decided_by != DECIDED_BY_FOREMAN or resource.holders is None:
        return None
    return resource
