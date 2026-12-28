"""The registry of resources, as a surface shows it (ADR-0051 decision 9).

The API and the CLI read resources here and nowhere else: a resource with
where it lives, who decides its use, its number of holders and who holds it
now. A secret is never in it, only the reference the resource was given.
"""

from __future__ import annotations

from typing import Any

from ..definitions.needs import usable_resources
from ..definitions.workflows import RUN_TESTS_ROLE
from ..domain.models import Lease, Project, Task
from ..domain.resources import (
    HOLD_KIND_STEP,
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
from .actors import show_actors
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

    def making_task(self, task_id: str, task_key: str) -> tuple[str | None, str | None]:
        """The key and title of the task that made a resource, or nothing once it is gone.

        A deleted task's id may be a new task's, whose key is another.
        """

        key, title, _step = self.task(task_id)
        return (key, title) if key in (task_key, task_id) else (None, None)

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


def _made_by_payload(
    resource: Resource, owners: _Owners, *, of_project: str | None
) -> dict[str, Any]:
    """Which task or person made a resource: ``kind`` is ``task``, ``person``, ``foreman`` or ``unknown``.

    Read for one project, a task of another is said without naming it.
    ``words`` says it in every case.
    """

    said: dict[str, Any] = {
        "kind": "unknown",
        "task_id": None,
        "task_key": None,
        "task_title": None,
        "project_id": None,
        #: Whether the task is still there; its key is kept when it is not.
        "task_exists": False,
        "another_project": False,
        "words": "not known",
    }
    task = resource.made_by_task
    if is_merge_resource(resource):
        return {**said, "kind": "foreman", "words": "Foreman, with the project"}
    if task is None:
        # An actor's name alone, so that a surface shows a person by login (services/actors.py).
        return {**said, "kind": "person", "words": resource.made_by} if resource.made_by else said
    if of_project is not None and task.project_id != of_project:
        return {**said, "kind": "task", "another_project": True, "words": "a task of another project"}
    key, title = owners.making_task(task.task_id, task.task_key)
    name = key or task.task_key or None
    words = f"task {name}" if name else "a task"
    return {
        **said,
        "kind": "task",
        "task_id": task.task_id,
        "task_key": name,
        "task_title": title,
        "project_id": task.project_id,
        "task_exists": key is not None,
        "words": words if key else f"{words}, no longer there",
    }


def _remove_how_words(resource: Resource) -> str:
    """How to remove a resource, or in words that it is not recorded or not removed."""

    backend = backend_of_steps_resource(resource)
    if is_merge_resource(resource):
        return "it is kept as long as the project"
    if backend is not None:
        return f"foreman resource max-parallel-steps {backend} unlimited"
    return resource.remove_how or "not recorded"


def resource_payload(
    resource: Resource,
    *,
    held_by: list[dict[str, Any]] | None = None,
    waiting: list[dict[str, Any]] | None = None,
    worker_names: dict[str, str] | None = None,
    used_by: list[str] | None = None,
    made_by: dict[str, Any],
) -> dict[str, Any]:
    """One resource: where it lives, who made it, who decides its use, its number, who holds it and who waits."""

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
        "made_by": made_by,
        #: As recorded, or None; the words say so when nothing is. Foreman never runs it.
        "remove_how": resource.remove_how or None,
        "remove_how_words": _remove_how_words(resource),
        "changed_by": resource.changed_by or None,
        "changed_at": resource.changed_at,
        #: The agent whose report recorded it, or None; and whether it still waits for an owner.
        "reported_by": resource.reported_by or None,
        "waits_confirmation": resource.waits_confirmation,
        "confirmed_by": resource.confirmed_by or None,
        "confirmed_at": resource.confirmed_at,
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
    which other projects use or hold it, nor which task of theirs made it: a
    reader of one project learns nothing of another (ADR-0050 section 2).
    Each then says how long it kept that project's own steps waiting in the
    active sprint (``waited_this_sprint``), or None when no sprint is active.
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
            made_by=_made_by_payload(resource, owners, of_project=of_project),
        )
        for resource in resources
    ]
    if of_project is not None:
        sprint = store.get_active_sprint(of_project)
        waited = store.resources_waited(sprint.id, ids) if sprint is not None else {}
        for payload in payloads:
            seconds, waits = waited.get(payload["id"], (0.0, 0))
            payload["waited_this_sprint"] = (
                {"seconds": round(seconds, 1), "waits": waits} if sprint is not None else None
            )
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


def resource_origin(store: ForemanStore, resource: Resource) -> dict[str, Any]:
    """Which task or person made a resource and how to remove it, as whoever changed it reads it."""

    return show_actors(
        store,
        {
            "made_by": _made_by_payload(resource, _Owners(store), of_project=resource.project_id),
            "remove_how_words": _remove_how_words(resource),
        },
    )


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


def resources_made_by_task(store: ForemanStore, task: Task) -> list[dict[str, Any]]:
    """The resources a task made that are still recorded, as its own project reads them.

    One of another project is said without naming it (ADR-0050 section 2).
    ``in_project`` is whether the task's project has it among its resources.
    """

    made = store.resources_made_by(task.id, task.task_key)
    project = store.get_project(task.project_id) if made else None
    if project is None:
        return []
    uses = {resource.id for resource in store.server_resources_of_project(project.id)}
    uses |= {resource.id for resource in _of_workers(store, project)}
    worker_names = {worker.id: worker.name for worker in store.list_workers()}
    found: list[dict[str, Any]] = []
    for resource in made:
        another = resource.project_id is not None and resource.project_id != project.id
        found.append(
            {
                "id": None if another else resource.id,
                "name": None if another else resource.name,
                "place": resource.place,
                "worker_name": worker_names.get(resource.worker_id or ""),
                "remove_how": None if another else resource.remove_how or None,
                "remove_how_words": "not shown here" if another else _remove_how_words(resource),
                "in_project": resource.project_id == project.id or resource.id in uses,
                "another_project": another,
                "waits_confirmation": resource.waits_confirmation,
            }
        )
    return found


def _in_test_run(store: ForemanStore, lease: Lease) -> bool:
    """Whether a resource is held for a run of the project's tests, by the engine's test step."""

    if lease.hold_kind != HOLD_KIND_STEP or not lease.run_id:
        return False
    run = store.get_run(lease.run_id)
    return run is not None and run.role_id == RUN_TESTS_ROLE


def resource_waits(
    store: ForemanStore, *, project_id: str, kind: str = HOLD_KIND_STEP
) -> dict[str, dict[str, Any]]:
    """What each task of a project that waits for its step's resources waits for, by task id.

    For each: the step, since when, the resources it asked for, and each
    one it could not take with who holds it, a task of this project by its
    key and another project's without naming it (ADR-0050 section 2), and
    whether a test run does. ``kind`` ``command`` gives the waits of the
    agents' own commands (``foreman resource hold``), whose steps run.
    """

    waits = store.open_resource_waits(project_id=project_id, kind=kind)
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
            leases = holders.get(resource_id, [])
            held_by = [holder_words(store, lease, project_id) for lease in leases]
            backend = backend_of_steps_resource(resource) if resource else None
            waits_for.append(
                {
                    "name": resource.name if resource else resource_id,
                    "place": resource.place if resource else None,
                    "held_by": held_by,
                    # Every one of its holders is a test run: what is waited for is that run.
                    "test_run": bool(leases) and all(_in_test_run(store, lease) for lease in leases),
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
