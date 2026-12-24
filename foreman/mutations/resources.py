"""Changes to the registry of resources (ADR-0051 decision 9).

A resource lives at the server, at a project or at a worker's machine, and
who may change it follows from where it lives:

- the server's and a worker's are host-level (ADR-0017): changed at the
  server's terminal (``host_level=True``), by an administrator when a person
  is signed in, and refused on any other surface;
- a project's are changed by an owner of the project, as its settings are.

A project names the server's resources it may use; an owner of the project
names them, and a project cannot remove a server's resource. What an agent
reports it made (``report_resource``) is recorded at its project and waits for
an owner (``confirm_resource``; ADR agents-report-resources). A resource is
the server's, not a project's operation, so these are functions of the store
like ``mutations.workers``, not operations of ``Mutations``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from ..domain.models import Project, Task
from ..domain.people import Person, instant_text
from ..domain.resources import (
    BACKEND_STEPS_PREFIX,
    BACKEND_WORDS,
    DECIDED_BY_FOREMAN,
    MERGE_RESOURCE,
    MakingTask,
    PLACE_PROJECT,
    PLACE_SERVER,
    PLACE_WORKER,
    Resource,
    ResourceError,
    ResourceReport,
    backend_of_steps_resource,
    backend_steps_name,
    backend_steps_resource,
    backend_steps_resource_id,
    clean_holders,
    clean_location,
    clean_remove_how,
    clean_resource_name,
    clean_secret_ref,
    is_merge_resource,
    new_resource_fields,
)
from ..domain.workers import Worker
from ..store import INTEGRITY_ERRORS, ForemanStore
from . import authority
from .authority import NotAllowed
from .base import FilingRefused, MutationError

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Place:
    """Where a resource lives: the server, one project, or one worker."""

    place: str
    project_id: str | None = None
    worker: Worker | None = None

    @property
    def worker_id(self) -> str | None:
        return self.worker.id if self.worker is not None else None

    @property
    def words(self) -> str:
        if self.place == PLACE_PROJECT:
            return f"project {self.project_id}"
        if self.place == PLACE_WORKER and self.worker is not None:
            return f"worker {self.worker.name}"
        return "the server"


def place_of(
    store: ForemanStore, *, project_id: str | None = None, worker_name: str | None = None
) -> Place:
    """The place a command names: a project, a worker, or (neither) the server."""

    if project_id and worker_name:
        raise MutationError("A resource is a project's or a worker's, not both: name one.")
    if project_id:
        if store.get_project(project_id) is None:
            raise MutationError(f"There is no project {project_id!r}.")
        return Place(PLACE_PROJECT, project_id=project_id)
    if worker_name:
        worker = store.get_worker_by_name(worker_name.strip().lower())
        if worker is None or worker.is_revoked:
            raise MutationError(f"There is no worker named {worker_name}.")
        return Place(PLACE_WORKER, worker=worker)
    return Place(PLACE_SERVER)


def _require(
    store: ForemanStore, person: Person | None, place: Place, *, host_level: bool, to: str
) -> None:
    """Refuse unless the caller may change resources at ``place``."""

    if place.place == PLACE_PROJECT:
        authority.require(store, person, place.project_id, authority.OWNER, to=to)
        return
    if not host_level:
        raise NotAllowed(
            f"The resources of {place.words} are host-level (ADR-0017): they are changed "
            "at the server's terminal, with `foreman resource`."
        )
    authority.require(store, person, None, authority.ADMINISTRATOR, to=to)


def _name(name: str) -> str:
    try:
        return clean_resource_name(name)
    except ResourceError as exc:
        raise MutationError(str(exc)) from exc


def _refuse_a_clash(store: ForemanStore, name: str, place: Place) -> None:
    """A server's resource's name means it alone: no project or worker has one so named.

    ``merge`` is every project's built-in resource: no one adds another.
    """

    if name == MERGE_RESOURCE:
        raise MutationError(
            f"{MERGE_RESOURCE} is the name of every project's own built-in resource, its merge "
            "(one merge at a time): Foreman makes it with the project. Choose another name."
        )
    if name.startswith(BACKEND_STEPS_PREFIX):
        raise MutationError(
            f"Names beginning {BACKEND_STEPS_PREFIX} are the server's caps on a backend's steps "
            "(max_parallel_steps), set with `foreman resource max-parallel-steps <backend> <N>`. "
            "Choose another name."
        )
    others = store.resources_named(name)
    if place.place == PLACE_SERVER:
        elsewhere = [item for item in others if item.place != PLACE_SERVER]
        if elsewhere:
            where = ", ".join(_owner_words(store, item) for item in elsewhere)
            raise MutationError(
                f"{name} is already the name of a resource of {where}. A server's resource "
                "has a name no project or worker uses: choose another."
            )
    elif any(item.place == PLACE_SERVER for item in others):
        raise MutationError(
            f"{name} is the name of a server's resource. A project or a worker names it to "
            "use it, and a resource of its own has another name."
        )


def _owner_words(store: ForemanStore, resource: Resource) -> str:
    if resource.place == PLACE_PROJECT:
        return f"project {resource.project_id}"
    if resource.place == PLACE_WORKER:
        worker = store.get_worker(resource.worker_id or "")
        return f"worker {worker.name if worker else resource.worker_id}"
    return "the server"


def _making_task(
    store: ForemanStore, ref: str, person: Person | None, project_id: str | None
) -> MakingTask:
    """The task named, by id or key, as the one that made a resource.

    A key two projects have is the task of the resource's own project. A task
    of a project the person is not in is not said to exist (ADR-0050 section 2).
    """

    named = store.get_task(ref)
    found = [named] if named is not None else store.find_tasks_by_key(ref)
    if person is not None:
        found = [task for task in found if authority.role_in(store, person, task.project_id) is not None]
    if len(found) > 1:
        found = [task for task in found if task.project_id == project_id] or found
    if not found:
        raise MutationError(f"There is no task {ref!r}.")
    if len(found) > 1:
        where = ", ".join(f"{task.project_id} ({task.id})" for task in found)
        raise MutationError(f"The key {ref} is in several projects: {where}. Give the task's id instead.")
    return MakingTask(task_id=found[0].id, task_key=found[0].task_key, project_id=found[0].project_id)


def add_resource(
    store: ForemanStore,
    name: str,
    *,
    project_id: str | None = None,
    worker_name: str | None = None,
    holders: object = None,
    manager: str | None = None,
    description: str | None = None,
    location: str | None = None,
    secret_ref: str | None = None,
    made_by_task: str | None = None,
    remove_how: str | None = None,
    person: Person | None = None,
    host_level: bool = False,
    actor: str = "",
    now: Clock = _utc_now,
) -> Resource:
    """Record a resource at the server, a project or a worker.

    A number of ``holders`` makes it Foreman's to count; a ``manager``'s name
    makes it decided outside Foreman; neither records it only. It was made by
    the task named (an id or a key), else by the ``actor`` that records it.
    """

    place = place_of(store, project_id=project_id, worker_name=worker_name)
    _require(store, person, place, host_level=host_level, to="add a resource there")
    cleaned = _name(name)
    try:
        fields = new_resource_fields(
            holders=holders,
            manager=manager,
            description=description,
            location=location,
            secret_ref=secret_ref,
            remove_how=remove_how,
        )
    except ResourceError as exc:
        raise MutationError(str(exc)) from exc
    _refuse_a_clash(store, cleaned, place)
    task = (
        _making_task(store, made_by_task, person, place.project_id) if made_by_task is not None else None
    )
    resource = Resource(
        id=f"resource-{uuid4().hex[:12]}",
        name=cleaned,
        place=place.place,
        project_id=place.project_id,
        worker_id=place.worker_id,
        created_by=actor,
        created_at=instant_text(now()),
        made_by_task=task,
        made_by="" if task is not None else actor,
        **fields,  # type: ignore[arg-type]
    )
    try:
        store.save_resource(resource)
    except INTEGRITY_ERRORS as exc:
        raise MutationError(f"{place.words.capitalize()} already has a resource named {cleaned}.") from exc
    return resource


def _to_change(store: ForemanStore, cleaned: str, place: Place, refusal: str) -> Resource:
    """The resource of that name at ``place``; ``refusal`` answers a project that names a server's."""

    resource = store.find_resource(cleaned, project_id=place.project_id, worker_id=place.worker_id)
    if resource is None:
        if place.place == PLACE_PROJECT and store.find_resource(cleaned) is not None:
            raise NotAllowed(refusal)
        raise MutationError(f"{place.words.capitalize()} has no resource named {cleaned}.")
    return resource


def change_resource(
    store: ForemanStore,
    name: str,
    *,
    project_id: str | None = None,
    worker_name: str | None = None,
    made_by_task: str | None = None,
    made_by_actor: bool = False,
    remove_how: str | None = None,
    location: str | None = None,
    secret_ref: str | None = None,
    person: Person | None = None,
    host_level: bool = False,
    actor: str = "",
    now: Clock = _utc_now,
) -> Resource:
    """Set or correct who made a resource, where it and its secret are, and how to remove it.

    ``made_by_actor`` says the ``actor`` made it and no task did. An empty
    text takes away what is recorded. Who changed the record last, and when,
    is kept with it. One an agent reported is confirmed by the correction.
    """

    if made_by_task is None and not made_by_actor and (remove_how, location, secret_ref) == (None,) * 3:
        raise MutationError(
            "Nothing to change: say who made the resource, where it is, where its secret is kept "
            "or how to remove it."
        )
    if made_by_task is not None and made_by_actor:
        raise MutationError("A resource was made by a task or by you, not both.")
    place = place_of(store, project_id=project_id, worker_name=worker_name)
    cleaned = _name(name)
    resource = _to_change(
        store,
        cleaned,
        place,
        f"{cleaned} is a resource of the server: a project cannot change it. An administrator "
        f"does, at the server's terminal: `foreman resource change {cleaned}`.",
    )
    _require(store, person, place, host_level=host_level, to="change a resource there")
    if is_merge_resource(resource) or backend_of_steps_resource(resource) is not None:
        raise MutationError(
            f"{cleaned} is Foreman's own: what made it and how it goes are not recorded by hand."
        )
    try:
        removal = clean_remove_how(remove_how) if remove_how is not None else None
        place_text = clean_location(location) if location is not None else None
        reference = clean_secret_ref(secret_ref) if secret_ref is not None else None
    except ResourceError as exc:
        raise MutationError(str(exc)) from exc
    maker: tuple[str, MakingTask | None] | None = None
    if made_by_task is not None:
        maker = ("", _making_task(store, made_by_task, person, place.project_id))
    elif made_by_actor:
        maker = (actor, None)
    at = instant_text(now())
    with store.atomic():
        changed = store.change_resource_record(
            resource.id,
            maker=maker,
            remove_how=removal,
            location=place_text,
            secret_ref=reference,
            changed_by=actor,
            changed_at=at,
        )
        store.confirm_resource(resource.id, confirmed_by=actor, confirmed_at=at)
    fresh = store.get_resource(resource.id) if changed else None
    if fresh is None:
        raise MutationError(f"{cleaned} was removed meanwhile.")
    return fresh


def confirm_resource(
    store: ForemanStore,
    name: str,
    *,
    project_id: str,
    person: Person | None = None,
    actor: str = "",
    now: Clock = _utc_now,
) -> Resource:
    """An owner confirms, as it is recorded, a resource an agent reported: steps may name it from now on."""

    place = place_of(store, project_id=project_id)
    cleaned = _name(name)
    resource = _to_change(
        store, cleaned, place, f"{cleaned} is a resource of the server: no agent reported it."
    )
    _require(store, person, place, host_level=False, to="confirm a resource there")
    if not store.confirm_resource(resource.id, confirmed_by=actor, confirmed_at=instant_text(now())):
        raise MutationError(f"{cleaned} does not wait to be confirmed.")
    fresh = store.get_resource(resource.id)
    if fresh is None:
        raise MutationError(f"{cleaned} was removed meanwhile.")
    return fresh


def report_resource(
    store: ForemanStore,
    project: Project,
    task: Task,
    report: ResourceReport,
    *,
    reported_by: str,
    digest: str,
    limit: int,
    now: Clock = _utc_now,
) -> Resource | None:
    """Record what an agent's ``resource`` signal says it made (ADR agents-report-resources).

    At the project, recorded only, made by ``task``, waiting for an owner to
    confirm it. ``None`` for a report recorded before (``digest``): it changes
    nothing, also when the resource was corrected or removed since. Refused
    with ``MutationError`` for a name in use, and with ``FilingRefused`` once
    the task's agents have reported ``limit`` of them.
    """

    place = Place(PLACE_PROJECT, project_id=project.id)
    at = instant_text(now())
    try:
        with store.atomic():
            store.assert_task_fence(task.id)
            if store.resource_report_recorded(project.id, digest):
                return None
            _refuse_a_clash(store, report.name, place)
            for other in store.resources_named(report.name):
                if other.place == PLACE_WORKER:
                    raise MutationError(f"{report.name} is already the name of a worker's resource.")
                if other.project_id == project.id:
                    raise MutationError(f"The project already has a resource named {report.name}.")
            reported = store.resource_reports_count(project.id, task.task_key)
            if reported >= limit:
                raise FilingRefused(
                    f"Refused: task {task.task_key} has reported {reported} resources, which is its "
                    f"limit (max_filings_per_task = {limit}); {report.name} was not recorded."
                )
            resource = store.save_resource(
                Resource(
                    id=f"resource-{uuid4().hex[:12]}",
                    name=report.name,
                    place=PLACE_PROJECT,
                    project_id=project.id,
                    location=report.location,
                    secret_ref=report.secret_ref,
                    remove_how=report.remove_how,
                    created_by=reported_by,
                    created_at=at,
                    made_by_task=MakingTask(task.id, task.task_key, project.id),
                    reported_by=reported_by,
                )
            )
            store.save_resource_report(
                project.id,
                digest=digest,
                task_key=task.task_key,
                resource_name=report.name,
                created_at=at,
            )
            return resource
    except INTEGRITY_ERRORS as exc:
        # Another task's step took the name meanwhile.
        raise MutationError(f"The project already has a resource named {report.name}.") from exc


def remove_resource(
    store: ForemanStore,
    name: str,
    *,
    project_id: str | None = None,
    worker_name: str | None = None,
    person: Person | None = None,
    host_level: bool = False,
) -> Resource:
    """Remove a resource. One something holds now, or a step still needs, is kept."""

    place = place_of(store, project_id=project_id, worker_name=worker_name)
    cleaned = _name(name)
    resource = _to_change(
        store,
        cleaned,
        place,
        f"{cleaned} is a resource of the server: a project cannot remove it. To stop "
        f"the project using it: `foreman resource use {cleaned} --project "
        f"{place.project_id} --off`.",
    )
    _require(store, person, place, host_level=host_level, to="remove a resource there")
    backend = backend_of_steps_resource(resource)
    if backend is not None:
        raise MutationError(
            f"{cleaned} is the server's cap on {BACKEND_WORDS[backend]} steps: lift it with "
            f"`foreman resource max-parallel-steps {backend} unlimited`."
        )
    if is_merge_resource(resource):
        raise MutationError(
            f"{cleaned} is project {resource.project_id}'s built-in resource, its merge (one "
            "merge at a time): it is kept as long as the project."
        )
    held = store.resource_holders([resource.id]).get(resource.id, [])
    if held:
        raise MutationError(
            f"{cleaned} is held now ({len(held)} holder{'s' if len(held) != 1 else ''}): "
            "remove it once it is given back."
        )
    if not resource.waits_confirmation:
        _refuse_while_needed(store, resource, to="remove it")
    store.delete_resource(resource.id)
    return resource


def _refuse_while_needed(
    store: ForemanStore, resource: Resource, *, to: str, project_id: str | None = None
) -> None:
    """Refuse a change that leaves a project's next tasks, or one that has started, without ``resource``.

    A task that has started runs the workflow it pinned, which the project
    may no longer use: only the steps still ahead of it count.
    """

    from ..definitions.layers import readable_definitions
    from ..definitions.needs import projects_needing, started_tasks_needing
    from ..definitions.task_workflow import started_tasks
    from ..definitions.workflow_choice import workflows_in_use

    def workflows_of(project, settings):  # noqa: ANN001, ANN202 - a Project and its ProjectSettings
        # Readable, not usable: another definition that does not load lets nothing go.
        defs = readable_definitions(store, project.id).workflows
        used = workflows_in_use(store, project, settings)
        return [(defs[wf_id], users) for wf_id, users in used.items() if wf_id in defs]

    def tasks_of(project):  # noqa: ANN001, ANN202 - a Project
        if project_id is not None and project.id != project_id:
            return []
        return [(found.task, found.pinned_workflow, found.steps) for found in started_tasks(store, project.id)]

    # A worker's may be another worker's too: for the next tasks, what is left
    # is checked where the workflow is loaded.
    of_next = projects_needing(store, resource, workflows_of) if resource.place != PLACE_WORKER else {}
    of_started = started_tasks_needing(store, resource, tasks_of)
    needing = {found: [*of_next.get(found, []), *of_started.get(found, [])] for found in {**of_next, **of_started}}
    if project_id is not None:
        needing = {found: why for found, why in needing.items() if found == project_id}
    elif resource.place == PLACE_SERVER:
        using = set(store.projects_naming([resource.id]).get(resource.id, []))
        needing = {found: why for found, why in needing.items() if found in using}
    if needing:
        whys = "; ".join(f"{found}: {', '.join(why)}" for found, why in needing.items())
        first = []
        if any(found in of_next for found in needing):
            first.append("change the workflows and settings named")
        if any(found in of_started for found in needing):
            first.append("let the tasks that have started finish, or cancel them")
        raise MutationError(
            f"The steps of {', '.join(needing)} need {resource.name} ({whys}): "
            f"{' and '.join(first)}, then {to}."
        )


def use_server_resource(
    store: ForemanStore,
    name: str,
    project_id: str,
    *,
    use: bool = True,
    person: Person | None = None,
    actor: str = "",
    now: Clock = _utc_now,
) -> tuple[Resource, bool]:
    """A project names (or, with ``use=False``, stops naming) a server's resource it may use.

    Returns the resource and whether anything changed.
    """

    place = place_of(store, project_id=project_id)
    authority.require(
        store, person, project_id, authority.OWNER, to="choose the server's resources it uses"
    )
    cleaned = _name(name)
    resource = store.find_resource(cleaned)
    if resource is None:
        raise MutationError(
            f"The server has no resource named {cleaned}. An administrator adds one at the "
            "server's terminal: `foreman resource add`."
        )
    backend = backend_of_steps_resource(resource)
    if backend is not None:
        raise MutationError(
            f"{cleaned} is the server's cap on {BACKEND_WORDS[backend]} steps: every project's "
            f"{BACKEND_WORDS[backend]} steps take it, and no project names it."
        )
    if use:
        changed = store.name_server_resource(
            place.project_id or project_id, resource.id, added_by=actor, at=instant_text(now())
        )
    else:
        _refuse_while_needed(
            store, resource, to="stop using it", project_id=place.project_id or project_id
        )
        changed = store.unname_server_resource(place.project_id or project_id, resource.id)
    return resource, changed


def check_worker_resources(
    store: ForemanStore, holders: Sequence[tuple[str, int]]
) -> list[tuple[str, int]]:
    """A new worker's resources, checked before the worker is made: names and numbers."""

    checked: dict[str, int] = {}
    for raw, number in holders:
        cleaned = _name(raw)
        try:
            checked[cleaned] = clean_holders(number)
        except ResourceError as exc:
            raise MutationError(str(exc)) from exc
        _refuse_a_clash(store, cleaned, Place(PLACE_WORKER))
    return list(checked.items())


def set_worker_resources(
    store: ForemanStore,
    worker_name: str,
    *,
    holders: Sequence[tuple[str, int]] = (),
    drop: Sequence[str] = (),
    person: Person | None = None,
    host_level: bool = False,
    actor: str = "",
    now: Clock = _utc_now,
) -> list[Resource]:
    """Give a worker's machine resources Foreman counts (``name=N``), or take them away.

    A name the worker has already gets the new number. Returns the
    worker's resources after the change.
    """

    place = place_of(store, worker_name=worker_name)
    _require(store, person, place, host_level=host_level, to="change a worker's resources")
    for raw, number in holders:
        cleaned = _name(raw)
        try:
            count = clean_holders(number)
        except ResourceError as exc:
            raise MutationError(str(exc)) from exc
        existing = store.find_resource(cleaned, worker_id=place.worker_id)
        if existing is None:
            add_resource(
                store,
                cleaned,
                worker_name=worker_name,
                holders=count,
                person=person,
                host_level=host_level,
                actor=actor,
                now=now,
            )
        elif existing.decided_by != DECIDED_BY_FOREMAN:
            raise MutationError(
                f"{place.words.capitalize()} has {cleaned} recorded, not counted: remove it first "
                "to have Foreman count it."
            )
        elif existing.holders != count:
            store.set_resource_holders(
                existing.id, count, changed_by=actor, changed_at=instant_text(now())
            )
    for raw in drop:
        remove_resource(
            store, raw, worker_name=worker_name, person=person, host_level=host_level
        )
    return store.list_resources(worker_id=place.worker_id)


def clean_backend(backend: str) -> str:
    """A backend a cap may be set for: ``claude_code``, ``codex`` or ``agy``."""

    cleaned = (backend or "").strip().lower().replace("-", "_")
    if cleaned not in BACKEND_WORDS:
        raise MutationError(
            f"{backend!r} is not a backend: one of {', '.join(sorted(BACKEND_WORDS))}."
        )
    return cleaned


def max_parallel_steps(store: ForemanStore, backend: str) -> int | None:
    """How many of ``backend``'s steps run at once on this server; None for unlimited."""

    resource = store.get_resource(backend_steps_resource_id(clean_backend(backend)))
    return resource.holders if resource is not None else None


def set_max_parallel_steps(
    store: ForemanStore,
    backend: str,
    number: object,
    *,
    person: Person | None = None,
    host_level: bool = False,
    actor: str = "",
    now: Clock = _utc_now,
) -> Resource | None:
    """Cap how many of a backend's steps run at once on this server (ADR-0051 decision 6).

    ``number`` is a whole number, 1 or more, or ``None`` (or ``"unlimited"``)
    for no cap, the default. The cap is the server's resource
    ``steps.<backend>``, Foreman counting that number: every agent step of
    the backend, of any project, takes it with its other resources, and a
    step that cannot waits at its step, keeping its place. Host-level
    (ADR-0017): set at the server's terminal. Lowering it or lifting it
    stops no step that runs: a lower number holds the next steps until
    fewer run. Returns the cap's resource, or None when there is none.
    """

    cleaned = clean_backend(backend)
    _require(
        store, person, Place(PLACE_SERVER), host_level=host_level, to="cap a backend's steps"
    )
    unlimited = number is None or (isinstance(number, str) and number.strip().lower() == "unlimited")
    resource_id = backend_steps_resource_id(cleaned)
    existing = store.get_resource(resource_id)
    if unlimited:
        if existing is not None:
            # The holds of the steps running keep the id, so a cap set again counts them.
            store.delete_resource(resource_id)
        return None
    try:
        count = clean_holders(number)
    except ResourceError as exc:
        raise MutationError(str(exc)) from exc
    if existing is None:
        clash = [item for item in store.resources_named(backend_steps_name(cleaned))]
        if clash:
            raise MutationError(
                f"{backend_steps_name(cleaned)} is already the name of a resource of "
                f"{_owner_words(store, clash[0])}: remove it first."
            )
        return store.save_resource(
            backend_steps_resource(
                cleaned, count, created_by=actor, created_at=instant_text(now())
            )
        )
    if existing.holders != count:
        store.set_resource_holders(
            resource_id, count, changed_by=actor, changed_at=instant_text(now())
        )
    return store.get_resource(resource_id)
