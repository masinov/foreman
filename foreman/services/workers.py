"""The server's workers, as a surface shows them (ADR-0047 section 4)."""

from __future__ import annotations

from typing import Any

from ..domain.resources import PLACE_WORKER
from ..domain.workers import Worker, WorkerStep
from ..store import ForemanStore


def worker_payload(
    worker: Worker,
    step: dict[str, Any] | None = None,
    resources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A worker without its secrets, the step it runs now (``None`` when idle) and its resources."""

    return {
        "id": worker.id,
        "name": worker.name,
        "labels": list(worker.labels),
        "project_ids": list(worker.project_ids),
        "enrolled": worker.is_enrolled,
        "created_by": worker.created_by,
        "created_at": worker.created_at,
        "enrolled_at": worker.enrolled_at,
        "last_seen_at": worker.last_seen_at,
        "revoked_at": worker.revoked_at,
        "self_update": dict(worker.self_update) or None,
        "step": step,
        "resources": list(resources or []),
    }


def _step_payload(store: ForemanStore, step: WorkerStep) -> dict[str, Any]:
    """The step a worker runs: its task, by key and title, and since when.

    A step of a sprint's workflow instance has no task: it names its
    instance and the sprint that owns it.
    """

    task = store.get_task(step.task_id) if step.task_id else None
    instance = store.get_workflow_instance(step.instance_id) if step.instance_id else None
    of_sprint = task is None and instance is not None and instance.owner_kind == "sprint"
    sprint = store.get_sprint(instance.owner_id) if of_sprint and instance is not None else None
    place = store.sprint_place(instance.owner_id) if of_sprint and instance is not None else None
    return {
        "id": step.id,
        "project_id": step.project_id,
        "task_id": step.task_id,
        "instance_id": step.instance_id,
        "sprint_id": instance.owner_id if instance is not None and instance.owner_kind == "sprint" else None,
        "sprint_title": sprint.title if sprint is not None else None,
        #: The step of the workflow it is, by its name there.
        "step": (
            task.workflow_current_step
            if task is not None
            else place.workflow_current_step if place is not None else None
        ),
        "task_key": task.task_key if task is not None else "",
        "task_title": task.title if task is not None else "",
        "backend": step.backend,
        "acquired_at": step.acquired_at,
        "lease_expires_at": step.lease_expires_at,
    }


def list_workers(store: ForemanStore) -> dict[str, Any]:
    """Every worker of the server, by name."""

    running: dict[str, WorkerStep] = {}
    for step in store.running_worker_steps():
        if step.worker_id and step.worker_id not in running:
            running[step.worker_id] = step
    resources: dict[str, list[dict[str, Any]]] = {}
    for resource in store.list_resources(place=PLACE_WORKER):
        resources.setdefault(resource.worker_id or "", []).append(
            {"name": resource.name, "decided_by": resource.decided_by, "holders": resource.holders}
        )
    return {
        "workers": [
            worker_payload(
                worker,
                _step_payload(store, running[worker.id]) if worker.id in running else None,
                resources.get(worker.id, []),
            )
            for worker in store.list_workers()
        ]
    }
