"""The registry of resources, as a surface shows it (ADR-0051 decision 9).

The API and the CLI read resources here and nowhere else: a resource with
where it lives, who decides its use, its number of holders and who holds it
now. A secret is never in it, only the reference the resource was given.
"""

from __future__ import annotations

from typing import Any

from ..definitions.needs import usable_resources
from ..domain.models import Lease, Project
from ..domain.resources import (
    PLACE_SERVER,
    Resource,
    ResourceWait,
    backend_of_steps_resource,
    backend_steps_words,
    is_merge_resource,
    sprint_of_writer,
)
from ..domain.settings import ProjectSettings
from ..history.holders import holder_words
from ..store import ForemanStore
from .errors import NotFoundError


class _Owners:
    """Who holds or waits, for a person: each task, sprint and step read once."""

    def __init__(self, store: ForemanStore) -> None:
        self._store = store
        self._tasks: dict[str, tuple[str | None, str | None, str | None]] = {}
        self._sprints: dict[str, tuple[str, str, str | None] | None] = {}

    def task(self, task_id: str | None) -> tuple[str | None, str | None, str | None]:
        """A task's key (else its id), its title and the step it is at; none of a task no longer there."""

        if not task_id:
            return None, None, None
        if task_id not in self._tasks:
            task = self._store.get_task(task_id)
            self._tasks[task_id] = (
                (task.task_key or task.id, task.title, task.workflow_current_step or None)
                if task is not None
                else (None, None, None)
            )
        return self._tasks[task_id]

    def sprint(self, instance_id: str | None) -> tuple[str | None, str | None, str | None]:
        """The id, title and step of the sprint a workflow instance is of."""

        if not instance_id:
            return None, None, None
        if instance_id not in self._sprints:
            instance = self._store.get_workflow_instance(instance_id)
            found = None
            if instance is not None and instance.owner_kind == "sprint":
                sprint = self._store.get_sprint(instance.owner_id)
                place = self._store.sprint_place(instance.owner_id)
                found = (
                    instance.owner_id,
                    sprint.title if sprint is not None else instance.owner_id,
                    place.workflow_current_step if place is not None else None,
                )
            self._sprints[instance_id] = found
        return self._sprints[instance_id] or (None, None, None)

    def payload(self, record: Lease | ResourceWait) -> dict[str, Any]:
        """The task, or the sprint when it has none, that holds or waits, and the step it is at."""

        writing = sprint_of_writer(record.task_id)
        if writing is not None:
            return self._writing(record, writing)
        task_key, task_title, step = self.task(record.task_id)
        sprint_id, sprint_title, sprint_step = (
            self.sprint(record.instance_id) if record.task_id is None else (None, None, None)
        )
        return {
            "project_id": record.project_id,
            "task_id": record.task_id,
            "task_key": task_key,
            "task_title": task_title,
            "instance_id": record.instance_id,
            "sprint_id": sprint_id,
            "sprint_title": sprint_title,
            "step": step or sprint_step,
            "another_project": False,
        }

    def _writing(self, record: Lease | ResourceWait, sprint_id: str) -> dict[str, Any]:
        """A sprint's commit in the integration worktree, which holds the merge: the sprint, and no task."""

        sprint = self._store.get_sprint(sprint_id)
        return {
            "project_id": record.project_id,
            "task_id": None,
            "task_key": None,
            "task_title": None,
            "instance_id": None,
            "sprint_id": sprint_id,
            "sprint_title": sprint.title if sprint is not None else sprint_id,
            "step": None,
            "another_project": False,
        }


def _holder_payload(lease: Lease, owners: _Owners) -> dict[str, Any]:
    return {
        **owners.payload(lease),
        "holder_id": lease.holder_id,
        "run_id": lease.run_id,
        #: ``step``, or ``command`` when an agent holds it for one command.
        "kind": lease.hold_kind,
        "acquired_at": lease.acquired_at,
        "expires_at": lease.expires_at,
    }


def _waiter_payload(wait: ResourceWait, owners: _Owners) -> dict[str, Any]:
    return {
        **owners.payload(wait),
        "holder_id": wait.holder_id,
        "run_id": None,
        "kind": wait.kind,
        "step": wait.step,
        "asked_at": wait.asked_at,
    }


def resource_payload(
    resource: Resource,
    *,
    held_by: list[dict[str, Any]] | None = None,
    waiting: list[dict[str, Any]] | None = None,
    worker_names: dict[str, str] | None = None,
    used_by: list[str] | None = None,
) -> dict[str, Any]:
    """One resource: where it lives, who decides its use, its number, who holds it and who waits."""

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
        "held_by": list(held_by or []),
        #: The steps (and commands) that wait for it, the first asked first.
        "waiting": list(waiting or []),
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
    waiting: dict[str, list[ResourceWait]] = {}
    if resources:
        for wait in store.open_resource_waits(kind=None):
            for resource_id in wait.blocking_ids:
                waiting.setdefault(resource_id, []).append(wait)
    owners = _Owners(store)
    worker_names: dict[str, str] = {}
    if any(resource.worker_id for resource in resources):
        worker_names = {worker.id: worker.name for worker in store.list_workers()}
    payloads = [
        resource_payload(
            resource,
            held_by=[_holder_payload(lease, owners) for lease in holders.get(resource.id, [])],
            waiting=[_waiter_payload(wait, owners) for wait in waiting.get(resource.id, [])],
            worker_names=worker_names,
            used_by=used_by.get(resource.id, []),
        )
        for resource in resources
    ]
    if of_project is not None:
        for payload in payloads:
            payload.pop("used_by_projects", None)
            for who in ("held_by", "waiting"):
                payload[who] = [
                    entry if entry["project_id"] == of_project else _another_projects(entry)
                    for entry in payload[who]
                ]
    return payloads


#: What a hold or a wait of another project still says: that there is one, and since when.
_SAID_OF_ANOTHER_PROJECT = frozenset({"acquired_at", "expires_at", "asked_at"})


def _another_projects(entry: dict[str, Any]) -> dict[str, Any]:
    """A hold or a wait of another project's task or sprint, said without naming it."""

    return {
        **{key: value if key in _SAID_OF_ANOTHER_PROJECT else None for key, value in entry.items()},
        "another_project": True,
    }


def _worker_id(store: ForemanStore, worker_name: str) -> str:
    worker = store.get_worker_by_name(worker_name.strip().lower())
    if worker is None or worker.is_revoked:
        raise NotFoundError(f"There is no worker named {worker_name}.")
    return worker.id


def _require_project(store: ForemanStore, project_id: str) -> Project:
    project = store.get_project(project_id)
    if project is None:
        raise NotFoundError(f"Project not found: {project_id}")
    return project


def _of_workers(store: ForemanStore, project: Project) -> list[Resource]:
    """The resources of the workers that may serve the project, as its steps may name them."""

    try:
        settings = ProjectSettings.from_raw(project.settings or {})
    except ValueError:
        # Settings that cannot be read stop its engine, not this page.
        return []
    usable = usable_resources(store, project, settings).of_workers
    return [resource for name in sorted(usable) for resource in usable[name]]


def list_resources(
    store: ForemanStore,
    *,
    project_id: str | None = None,
    worker_name: str | None = None,
    server_only: bool = False,
) -> dict[str, Any]:
    """Resources: every one of the server, or one project's, worker's or the server's own.

    A project's listing holds its own resources, the server's it names
    (``uses``), those of the workers that may serve it (``of_workers``) and
    the server's caps on a backend's steps (``caps``), which its agents'
    steps take without naming them: everything its steps may hold.
    """

    if project_id is not None:
        project = _require_project(store, project_id)
        own = store.list_resources(project_id=project_id)
        uses = store.server_resources_of_project(project_id)
        return {
            "project_id": project_id,
            "resources": _payloads(store, own, of_project=project_id),
            "uses": _payloads(store, uses, of_project=project_id),
            "of_workers": _payloads(store, _of_workers(store, project), of_project=project_id),
            "caps": _payloads(
                store,
                [r for r in store.list_resources(place=PLACE_SERVER) if backend_of_steps_resource(r)],
                of_project=project_id,
            ),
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
    found: dict[str, dict[str, Any]] = {}
    for wait in waits:
        if wait.task_id is None or sprint_of_writer(wait.task_id) is not None:
            continue
        waits_for = []
        for resource_id in wait.blocking_ids:
            resource = resources.get(resource_id)
            held_by = [holder_words(store, lease, project_id) for lease in holders.get(resource_id, [])]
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
