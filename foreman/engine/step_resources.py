"""A workflow step's resources, taken before it starts and given back when it ends.

ADR-0051 decision 9. A step names what it needs (``needs`` in the workflow,
and what a task's labels add through ``label_needs``). Before the step
starts the engine takes every one of them together, in one fixed order, as
leases (``ForemanStore.take_resources``): a holder (the task, and its run
once it has one), a time limit, renewed by the task's heartbeat. It gives
them back when the step ends, however it ends; a killed engine's lapse.

A step that cannot take them waits: the task keeps its step and its place,
the engine goes on with other work it may do, and every pass asks again.
The steps that wait for a resource, of any project, take it in the order
they asked. What a task waits for, and who holds it, is on the task
(``engine.resource_wait``), and the time it waited for each resource when
it takes them (``engine.resource_waited``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..definitions.needs import StepPlans, plans_for_step
from ..definitions.workflows import WorkflowDefinition, WorkflowStep
from ..domain.leases import generate_lease_token
from ..domain.models import Lease, Project, Sprint, Task
from ..domain.resources import ResourceTake, backend_of_steps_resource, backend_steps_words
from ..domain.workflow_instances import SprintPlace
from ..history.records import RunRecords
from ..store import ForemanStore
from .leasing import TaskLeases
from .limits import resolve_project_settings

#: The event a task gets when its step starts waiting for resources.
RESOURCE_WAIT_EVENT = "engine.resource_wait"
#: The event a task gets when its step takes resources it waited for.
RESOURCE_WAITED_EVENT = "engine.resource_waited"
#: The event a task blocked by a resource it can no longer have gets.
RESOURCE_REFUSED_EVENT = "engine.resource_refused"


class StepResourcesError(Exception):
    """A step needs a resource the project can no longer have: a person must act."""


@dataclass(frozen=True, slots=True)
class StepHold:
    """What asking for a step's resources came to."""

    #: True when the step may start (it holds what it needs, or needs nothing held).
    ready: bool
    #: Words for a wait: "staging is held by FOR-40".
    reason: str = ""
    #: The lease token of a sprint step's held resources (None when nothing is held or for a task, whose TaskLeases keeps it).
    token: str | None = None


def holder_words(store: ForemanStore, lease: Lease, project_id: str) -> str:
    """Who holds a resource, as a task or sprint of this project or another's says it."""

    if lease.project_id != project_id:
        return "another project" if lease.task_id is None else "a task of another project"
    if lease.task_id is None and lease.instance_id:
        instance = store.get_workflow_instance(lease.instance_id)
        if instance is not None and instance.owner_kind == "sprint":
            sprint = store.get_sprint(instance.owner_id)
            return f"sprint {sprint.title!r}" if sprint is not None else f"sprint {instance.owner_id}"
        return "a step that is ending"
    task = store.get_task(lease.task_id) if lease.task_id else None
    if task is None:
        return "a step that is ending"
    return task.task_key or task.id


def wait_words(store: ForemanStore, take: ResourceTake, plans: StepPlans, project_id: str) -> str:
    """"staging is held by FOR-40; gpu (box) is waited for by 1 step that asked first"."""

    parts: list[str] = []
    for resource_id in take.blocking:
        resource = plans.resources.get(resource_id)
        name = resource.name if resource is not None else resource_id
        if resource is not None and resource.place == "worker" and len(plans.plans) > 1:
            worker = store.get_worker(resource.worker_id) if resource.worker_id else None
            name = f"{name} ({worker.name if worker else resource.worker_id})"
        backend = backend_of_steps_resource(resource) if resource is not None else None
        if backend is not None:
            # A backend's cap (max_parallel_steps): "Claude Code runs 1 step at once here".
            name = f"{name} ({backend_steps_words(backend, resource.holders)})"
        holders = take.holders.get(resource_id, [])
        ahead = take.ahead.get(resource_id, 0)
        said = []
        if holders:
            said.append("held by " + ", ".join(holder_words(store, lease, project_id) for lease in holders))
        if ahead:
            said.append(f"asked for first by {ahead} step{'s' if ahead != 1 else ''} still waiting")
        parts.append(f"{name} is " + " and ".join(said or ["taken"]))
    return "; ".join(parts)


class StepResources:
    """Takes and gives back the resources of one engine's steps."""

    def __init__(self, store: ForemanStore, *, leases: TaskLeases, records: RunRecords) -> None:
        self.store = store
        self.leases = leases
        self.records = records

    def take(
        self, project: Project, task: Task, step: WorkflowStep, *, backend: str | None = None
    ) -> StepHold:
        """Take every resource the task's step needs, or say what it waits for.

        ``backend`` is an agent step's (its role's): where the server caps
        that backend's steps (``max_parallel_steps``), the step takes the cap
        with its other resources.

        Raises ``StepResourcesError`` for a resource the project can no
        longer have (removed, or no longer used since the workflow loaded).
        """

        settings = resolve_project_settings(project)
        plans = plans_for_step(self.store, project, task, step, settings, backend=backend)
        if not plans.needs:
            # Nothing to wait for: a wait left from a cap since lifted ends.
            self.store.leave_resource_wait(task.id)
            return StepHold(ready=True)
        if plans.unknown:
            raise StepResourcesError(
                f"Step {step.id!r} needs {', '.join(plans.unknown)}, which project "
                f"{project.id} can no longer use. Name the resource again (`foreman resource "
                "use` or `add`) or change the step's needs, then unblock the task."
            )
        if not plans.holds_anything:
            # Only resources nobody counts: recorded, never held.
            self.store.leave_resource_wait(task.id)
            return StepHold(ready=True)
        token = generate_lease_token()
        take = self.store.take_resources(
            project_id=project.id,
            task_id=task.id,
            step=step.id,
            holder_id=self.leases.holder_id,
            lease_token=token,
            needs=plans.needs,
            plans=plans.plans,
        )
        if take.missing:
            raise StepResourcesError(
                f"Step {step.id!r} needs a resource that is no longer in the registry "
                f"({', '.join(take.missing)}). Name it again or change the step's needs, "
                "then unblock the task."
            )
        if take.ready:
            self.leases.hold_resources(task.id, token)
            if take.wait is not None:
                self._record_waited(task, step, take, plans)
            return StepHold(ready=True)
        reason = wait_words(self.store, take, plans, project.id)
        if take.started_waiting:
            self._record_wait(task, step, take, plans, reason)
        return StepHold(ready=False, reason=reason)

    def still_waits(
        self,
        project: Project,
        task: Task,
        workflow: WorkflowDefinition,
        *,
        backend_of: Callable[[WorkflowStep], str | None] | None = None,
    ) -> str | None:
        """Why a task part-way still waits for its step's resources, or None when it does not.

        ``backend_of`` gives an agent step's backend, for the server's cap on
        that backend's steps.

        Asked by the task choice at every pass: it keeps the task's wait
        alive, and a task whose resources can be taken now (in its turn) is
        chosen to take them. A task with no wait open waits for nothing.
        """

        waits = self.store.open_resource_waits(task_id=task.id)
        if not waits:
            return None
        wait = waits[0]
        step = workflow.get_step(task.workflow_current_step or "")
        if step is None or step.id != wait.step:
            self.store.leave_resource_wait(task.id)
            return None
        settings = resolve_project_settings(project)
        backend = backend_of(step) if backend_of is not None else None
        plans = plans_for_step(self.store, project, task, step, settings, backend=backend)
        if not plans.holds_anything or plans.unknown:
            # The runner says what is wrong when it asks.
            return None
        take = self.store.take_resources(
            project_id=project.id,
            task_id=task.id,
            step=step.id,
            holder_id=self.leases.holder_id,
            lease_token="",
            needs=plans.needs,
            plans=plans.plans,
            take=False,
        )
        if take.ready or take.missing:
            return None
        return wait_words(self.store, take, plans, project.id)

    def give_back(self, task_id: str) -> int:
        """Give back what the task's step holds, and what its commands still hold.

        A command's hold (``foreman resource hold``) is given back by the
        command when it ends; one its agent left behind ends with the step.
        Returns the number of the step's own resources given back.
        """

        given = self.leases.give_back_resources(task_id)
        try:
            self.store.release_command_holds(task_id)
        except Exception:  # noqa: BLE001 - the step's own end must stand; the holds lapse
            pass
        return given

    def take_for_sprint(
        self, project: Project, sprint: Sprint, place: SprintPlace, step: WorkflowStep
    ) -> StepHold:
        """Take every resource a sprint's check step needs, or say what it waits for.

        Raises ``StepResourcesError`` for a resource the project can no longer
        use (removed, or no longer usable since the workflow loaded).
        """

        settings = resolve_project_settings(project)
        plans = plans_for_step(self.store, project, None, step, settings)
        if not plans.needs:
            self.store.leave_resource_wait(instance_id=place.instance.id)
            return StepHold(ready=True)
        if plans.unknown:
            raise StepResourcesError(
                f"Step {step.id!r} needs {', '.join(plans.unknown)}, which project "
                f"{project.id} can no longer use. Name the resource again (`foreman resource "
                "use` or `add`) or change the step's needs, then unblock the sprint."
            )
        if not plans.holds_anything:
            self.store.leave_resource_wait(instance_id=place.instance.id)
            return StepHold(ready=True)
        token = generate_lease_token()
        take = self.store.take_resources(
            project_id=project.id,
            instance_id=place.instance.id,
            step=step.id,
            holder_id=self.leases.holder_id,
            lease_token=token,
            needs=plans.needs,
            plans=plans.plans,
        )
        if take.missing:
            raise StepResourcesError(
                f"Step {step.id!r} needs a resource that is no longer in the registry "
                f"({', '.join(take.missing)}). Name it again or change the step's needs, "
                "then unblock the sprint."
            )
        if take.ready:
            if take.wait is not None:
                self._record_sprint_waited(sprint, step, take, plans)
            return StepHold(ready=True, token=token)
        reason = wait_words(self.store, take, plans, project.id)
        if take.started_waiting:
            self._record_sprint_wait(sprint, step, take, plans, reason)
        return StepHold(ready=False, reason=reason)

    def give_back_for_sprint(self, instance_id: str, token: str | None) -> int:
        """Give back what a sprint's check step holds, and any command holds left behind."""

        given = 0
        if token is not None:
            try:
                given = self.store.release_resource_leases(
                    instance_id=instance_id,
                    holder_id=self.leases.holder_id,
                    lease_token=token,
                )
            except Exception:  # noqa: BLE001 - the step's own end must stand; the holds lapse
                pass
        try:
            self.store.release_command_holds(instance_id=instance_id)
        except Exception:  # noqa: BLE001 - the step's own end must stand; the holds lapse
            pass
        return given

    def _record_sprint_wait(
        self, sprint: Sprint, step: WorkflowStep, take: ResourceTake, plans: StepPlans, reason: str
    ) -> None:
        line = f"Step {step.id} waits for its resources: {reason}."
        self.records.emit_sprint_event(
            sprint,
            RESOURCE_WAIT_EVENT,
            {
                "sprint_id": sprint.id,
                "step": step.id,
                "needs": list(plans.needs),
                "waits_for": self._names(plans, take.blocking),
                "wait_id": take.wait.id if take.wait else None,
                "reason": line,
            },
        )

    def _record_sprint_waited(
        self, sprint: Sprint, step: WorkflowStep, take: ResourceTake, plans: StepPlans
    ) -> None:
        waited = [
            {**named, "seconds": round(float(take.waited.get(named["resource_id"], 0.0)), 1)}  # type: ignore[arg-type]
            for named in self._names(plans, sorted(take.waited))
        ]
        longest = max((float(item["seconds"]) for item in waited), default=0.0)  # type: ignore[arg-type]
        words = ", ".join(f"{item['name']} {item['seconds']}s" for item in waited) or "nothing"
        line = f"Step {step.id} took its resources after waiting: {words}."
        self.records.emit_sprint_event(
            sprint,
            RESOURCE_WAITED_EVENT,
            {
                "sprint_id": sprint.id,
                "step": step.id,
                "needs": list(plans.needs),
                "taken": self._names(plans, take.taken),
                "waited": waited,
                "longest_seconds": round(longest, 1),
                "asked_at": take.wait.asked_at if take.wait else None,
                "reason": line,
            },
        )

    def _names(self, plans: StepPlans, resource_ids: object) -> list[dict[str, object]]:
        return [
            {
                "resource_id": resource_id,
                "name": plans.resources[resource_id].name if resource_id in plans.resources else resource_id,
                "place": plans.resources[resource_id].place if resource_id in plans.resources else None,
            }
            for resource_id in resource_ids  # type: ignore[attr-defined]
        ]

    def _record_wait(
        self, task: Task, step: WorkflowStep, take: ResourceTake, plans: StepPlans, reason: str
    ) -> None:
        line = f"Step {step.id} waits for its resources: {reason}."
        run = self.records.create_system_run(
            task, workflow_step=step.id, outcome="noted", detail=line
        )
        self.records.emit_event(
            run,
            RESOURCE_WAIT_EVENT,
            {
                "step": step.id,
                "needs": list(plans.needs),
                "waits_for": self._names(plans, take.blocking),
                "wait_id": take.wait.id if take.wait else None,
                "reason": line,
            },
        )

    def _record_waited(
        self, task: Task, step: WorkflowStep, take: ResourceTake, plans: StepPlans
    ) -> None:
        waited = [
            {**named, "seconds": round(float(take.waited.get(named["resource_id"], 0.0)), 1)}  # type: ignore[arg-type]
            for named in self._names(plans, sorted(take.waited))
        ]
        longest = max((float(item["seconds"]) for item in waited), default=0.0)  # type: ignore[arg-type]
        words = ", ".join(f"{item['name']} {item['seconds']}s" for item in waited) or "nothing"
        line = f"Step {step.id} took its resources after waiting: {words}."
        run = self.records.create_system_run(
            task, workflow_step=step.id, outcome="success", detail=line
        )
        self.records.emit_event(
            run,
            RESOURCE_WAITED_EVENT,
            {
                "step": step.id,
                "needs": list(plans.needs),
                "taken": self._names(plans, take.taken),
                "waited": waited,
                "longest_seconds": round(longest, 1),
                "asked_at": take.wait.asked_at if take.wait else None,
                "reason": line,
            },
        )
