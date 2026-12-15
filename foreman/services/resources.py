"""The registry of resources, as a surface shows it (ADR-0051 decision 9).

The API and the CLI read resources here and nowhere else: a resource with
where it lives, who decides its use, its number of holders and who holds it
now. A secret is never in it, only the reference the resource was given.
"""

from __future__ import annotations

from typing import Any

from ..domain.models import Lease
from ..domain.resources import (
    PLACE_SERVER,
    Resource,
    backend_of_steps_resource,
    backend_steps_words,
    is_merge_resource,
)
from ..store import ForemanStore
from .errors import NotFoundError


def _holder_payload(
    lease: Lease,
    task_keys: dict[str, str] | None = None,
    sprint_holders: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    sprint = (
        (sprint_holders or {}).get(lease.instance_id or "")
        if lease.task_id is None and lease.instance_id
        else None
    )
    return {
        "holder_id": lease.holder_id,
        "project_id": lease.project_id,
        "task_id": lease.task_id,
        "task_key": (task_keys or {}).get(lease.task_id or "") if lease.task_id else None,
        "instance_id": lease.instance_id,
        "sprint_id": sprint[0] if sprint is not None else None,
        "sprint_title": sprint[1] if sprint is not None else None,
        "run_id": lease.run_id,
        "acquired_at": lease.acquired_at,
        "expires_at": lease.expires_at,
        "another_project": False,
    }


def resource_payload(
    resource: Resource,
    *,
    holders: list[Lease] | None = None,
    worker_names: dict[str, str] | None = None,
    used_by: list[str] | None = None,
    task_keys: dict[str, str] | None = None,
    sprint_holders: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """One resource: where it lives, who decides its use, its number and its holders."""

    payload: dict[str, Any] = {
        "id": resource.id,
        "name": resource.name,
        "place": resource.place,
        "project_id": resource.project_id,
        "worker_id": resource.worker_id,
        "worker_name": (worker_names or {}).get(resource.worker_id or "", None),
        "decided_by": resource.decided_by,
        "holders": resource.holders,
        "manager": resource.manager or None,
        "description": resource.description,
        "location": resource.location,
        "secret_ref": resource.secret_ref or None,
        "created_by": resource.created_by,
        "created_at": resource.created_at,
        "held_by": [_holder_payload(lease, task_keys, sprint_holders) for lease in holders or []],
        #: A project's merge (ADR-0051 decision 4): made with the project, never removed.
        "built_in": is_merge_resource(resource),
        #: The backend whose steps it caps (``max_parallel_steps``), for the
        #: server's ``steps.<backend>``: every project's steps of it take it.
        "caps_backend": backend_of_steps_resource(resource),
    }
    if resource.place == PLACE_SERVER and payload["caps_backend"] is None:
        payload["used_by_projects"] = list(used_by or [])
    return payload


def _payloads(
    store: ForemanStore, resources: list[Resource], *, of_project: str | None = None
) -> list[dict[str, Any]]:
    """Resources as payloads.

    Read for one project (``of_project``), a server's resource does not say
    which other projects use or hold it: a reader of one project learns
    nothing of another (ADR-0050 section 2).
    """

    ids = [resource.id for resource in resources]
    holders = store.resource_holders(ids)
    used_by = store.projects_naming([r.id for r in resources if r.place == PLACE_SERVER])
    task_keys: dict[str, str] = {}
    sprint_holders: dict[str, tuple[str, str]] = {}
    for lease in (lease for held in holders.values() for lease in held):
        if lease.task_id and lease.task_id not in task_keys:
            task = store.get_task(lease.task_id)
            if task is not None:
                task_keys[lease.task_id] = task.task_key or task.id
        elif lease.task_id is None and lease.instance_id and lease.instance_id not in sprint_holders:
            instance = store.get_workflow_instance(lease.instance_id)
            if instance is not None and instance.owner_kind == "sprint":
                sprint = store.get_sprint(instance.owner_id)
                sprint_holders[lease.instance_id] = (
                    instance.owner_id,
                    sprint.title if sprint is not None else instance.owner_id,
                )
    worker_names: dict[str, str] = {}
    if any(resource.worker_id for resource in resources):
        worker_names = {worker.id: worker.name for worker in store.list_workers()}
    payloads = [
        resource_payload(
            resource,
            holders=holders.get(resource.id, []),
            worker_names=worker_names,
            used_by=used_by.get(resource.id, []),
            task_keys=task_keys,
            sprint_holders=sprint_holders,
        )
        for resource in resources
    ]
    if of_project is not None:
        for payload in payloads:
            payload.pop("used_by_projects", None)
            payload["held_by"] = [
                holder if holder["project_id"] == of_project else _another_projects(holder)
                for holder in payload["held_by"]
            ]
    return payloads


def _another_projects(holder: dict[str, Any]) -> dict[str, Any]:
    """A hold by another project's task or sprint, said without naming it."""

    return {
        **holder,
        "holder_id": None,
        "project_id": None,
        "task_id": None,
        "task_key": None,
        "instance_id": None,
        "sprint_id": None,
        "sprint_title": None,
        "run_id": None,
        "another_project": True,
    }


def _worker_id(store: ForemanStore, worker_name: str) -> str:
    worker = store.get_worker_by_name(worker_name.strip().lower())
    if worker is None or worker.is_revoked:
        raise NotFoundError(f"There is no worker named {worker_name}.")
    return worker.id


def _require_project(store: ForemanStore, project_id: str) -> None:
    if store.get_project(project_id) is None:
        raise NotFoundError(f"Project not found: {project_id}")


def list_resources(
    store: ForemanStore,
    *,
    project_id: str | None = None,
    worker_name: str | None = None,
    server_only: bool = False,
) -> dict[str, Any]:
    """Resources: every one of the server, or one project's, worker's or the server's own.

    A project's listing holds its own resources and the server's it names
    (``uses``): everything its steps may ask for.
    """

    if project_id is not None:
        _require_project(store, project_id)
        own = store.list_resources(project_id=project_id)
        uses = store.server_resources_of_project(project_id)
        return {
            "project_id": project_id,
            "resources": _payloads(store, own, of_project=project_id),
            "uses": _payloads(store, uses, of_project=project_id),
        }
    if worker_name is not None:
        worker_id = _worker_id(store, worker_name)
        return {"resources": _payloads(store, store.list_resources(worker_id=worker_id))}
    if server_only:
        return {"resources": _payloads(store, store.list_resources(place=PLACE_SERVER))}
    return {"resources": _payloads(store, store.list_resources())}


def show_resource(
    store: ForemanStore,
    name: str,
    *,
    project_id: str | None = None,
    worker_name: str | None = None,
) -> dict[str, Any]:
    """One resource by name: the project's or worker's given, else the server's.

    For a project, a name it does not have of its own is looked for among
    the server's resources it names.
    """

    cleaned = (name or "").strip().lower()
    resource: Resource | None
    if project_id is not None:
        _require_project(store, project_id)
        resource = store.find_resource(cleaned, project_id=project_id)
        if resource is None:
            resource = next(
                (r for r in store.server_resources_of_project(project_id) if r.name == cleaned),
                None,
            )
        where = f"project {project_id}"
    elif worker_name is not None:
        resource = store.find_resource(cleaned, worker_id=_worker_id(store, worker_name))
        where = f"worker {worker_name}"
    else:
        resource = store.find_resource(cleaned)
        where = "the server"
    if resource is None:
        raise NotFoundError(f"There is no resource named {cleaned} at {where}.")
    return {"resource": _payloads(store, [resource], of_project=project_id)[0]}


def resource_waits(store: ForemanStore, *, project_id: str) -> dict[str, dict[str, Any]]:
    """What each task of a project that waits for its step's resources waits for, by task id.

    For each: the step, since when, the resources it asked for, and each
    one it could not take with who holds it, a task of this project by its
    key and another project's without naming it (ADR-0050 section 2).
    """

    waits = store.open_resource_waits(project_id=project_id)
    if not waits:
        return {}
    blocking = sorted({resource_id for wait in waits for resource_id in wait.blocking_ids})
    holders = store.resource_holders(blocking)
    resources = {resource_id: store.get_resource(resource_id) for resource_id in blocking}
    keys: dict[str, str] = {}

    def holder_words(lease: Lease) -> str:
        if lease.project_id != project_id:
            return "another project" if lease.task_id is None else "a task of another project"
        if not lease.task_id:
            if lease.instance_id:
                instance = store.get_workflow_instance(lease.instance_id)
                if instance is not None and instance.owner_kind == "sprint":
                    sprint = store.get_sprint(instance.owner_id)
                    return f"sprint {sprint.title!r}" if sprint else f"sprint {instance.owner_id}"
            return "a step that is ending"
        if lease.task_id not in keys:
            task = store.get_task(lease.task_id)
            keys[lease.task_id] = (task.task_key or task.id) if task else lease.task_id
        return keys[lease.task_id]

    found: dict[str, dict[str, Any]] = {}
    for wait in waits:
        if wait.task_id is None:
            continue
        waits_for = []
        for resource_id in wait.blocking_ids:
            resource = resources.get(resource_id)
            held_by = [holder_words(lease) for lease in holders.get(resource_id, [])]
            backend = backend_of_steps_resource(resource) if resource else None
            waits_for.append(
                {
                    "name": resource.name if resource else resource_id,
                    "place": resource.place if resource else None,
                    "held_by": held_by,
                    # A backend's cap: "Claude Code runs 1 step at once here".
                    "cap": backend_steps_words(backend, resource.holders)
                    if backend and resource
                    else None,
                }
            )

        def said(item: dict[str, Any]) -> str:
            why = (
                f"held by {', '.join(item['held_by'])}"
                if item["held_by"]
                else "its turn has not come"
            )
            if item["cap"]:
                why = f"{item['cap']}; {why}"
            return f"{item['name']} ({why})"

        words = "; ".join(said(item) for item in waits_for)
        found[wait.task_id] = {
            "step": wait.step,
            "asked_at": wait.asked_at,
            "needs": list(wait.needs),
            "waits_for": waits_for,
            "words": words,
        }
    return found
