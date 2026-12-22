"""Which project a request is about, and whether its person may see it.

Only a project's owners and members, and administrators, see it (ADR-0050
section 2). A route names what it is about in its path: a project, or a
task, a sprint, a run, a proposal, a gate, a token or a channel of one.
``require_visible`` finds that project and answers as if the record did not
exist when the person is not one of its people, so a path says nothing about
a project its reader is not in. A test holds that every route's path is
known here (``tests/test_project_members.py``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from ..domain.models import Task
from ..domain.people import Person
from ..mutations import authority
from ..store import ForemanStore
from .errors import InvalidRequestError, NotFoundError


def resolve_task_ref(
    store: ForemanStore,
    task_ref: str,
    *,
    person: Person | None = None,
    project_id: str | None = None,
) -> Task | None:
    """Resolve a task by id or by task key (``FOR-56``), respecting visibility.

    An id wins. A key is matched only against projects ``person`` may see (all
    projects when ``person`` is ``None`` or an administrator), so a stranger
    never learns of another project's key. Raises :class:`InvalidRequestError`
    when the same key appears in more than one visible project.
    """

    task = store.get_task(task_ref)
    if task is not None:
        return task
    matches = store.find_tasks_by_key(task_ref, project_id=project_id)
    if person is not None and not person.is_administrator:
        matches = [
            match
            for match in matches
            if authority.role_in(store, person, match.project_id) is not None
        ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        listing = ", ".join(f"{match.project_id} ({match.id})" for match in matches)
        raise InvalidRequestError(
            f"The key {task_ref} is in several projects: {listing}. Give the task's id instead."
        )
    return None


def _of(get: str) -> Callable[[ForemanStore, str], str | None]:
    def project_id(store: ForemanStore, value: str) -> str | None:
        record = getattr(store, get)(value)
        return getattr(record, "project_id", None) if record is not None else None

    return project_id


def _of_project(store: ForemanStore, value: str) -> str | None:
    return value if store.get_project(value) is not None else None


#: For each name a route's path uses, how the project it belongs to is found
#: and what the record is called when it is refused.
SCOPES: dict[str, tuple[Callable[[ForemanStore, str], str | None], str]] = {
    "project_id": (_of_project, "Project"),
    "task_id": (_of("get_task"), "Task"),
    "sprint_id": (_of("get_sprint"), "Sprint"),
    "run_id": (_of("get_run"), "Run"),
    "proposal_id": (_of("get_proposal"), "Proposal"),
    "gate_id": (_of("get_decision_gate"), "Decision gate"),
    "token_id": (_of("get_api_token"), "API token"),
    "channel_id": (_of("get_notification_destination"), "Notification channel"),
    "waiver_id": (_of("get_transition"), "Waiver"),
}

#: Names in a path that are read inside a project the path also names, or
#: that name no project's record: a person, a one-time link's secret, a role
#: or workflow of the workspace.
UNSCOPED: frozenset[str] = frozenset(
    {
        "finding",
        "note",
        "task",
        "person_id",
        "secret",
        "definition_id",
        "user_code",
        "personal_token_id",
        # A step sent to a worker: the worker's own credential opens it.
        "step_id",
        # The model gateway's relay: the gateway credential of a step opens it.
        "provider",
        "upstream_path",
        # A resource's name, read inside the project the path also names (or admin-only).
        "resource_name",
        # A worker's name: administrator-only.
        "worker_name",
        # What a step's command asks of a resource it holds (ask, renew, ...):
        # the step's credential opens it, as ``step_id``.
        "hold_action",
    }
)


def require_visible(
    store: ForemanStore, person: Person | None, path: Mapping[str, str]
) -> None:
    """Answer "not found" when the path names a project the person is not in.

    A record that does not exist is left to the route, which says so in its
    own words. Nothing is checked when nobody is signed in: the request
    carries another credential (another system's token, ADR-0013).
    """

    if person is None or person.is_administrator:
        return
    for name, value in path.items():
        scope = SCOPES.get(name)
        if scope is None:
            continue
        find, called = scope
        project_id = find(store, value)
        if project_id is not None and authority.role_in(store, person, project_id) is None:
            raise NotFoundError(f"{called} not found: {value}")
