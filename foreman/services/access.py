"""Who is acting, who can reach Foreman, and where it tells people (workspace settings).

These are the reads and writes behind the workspace settings page. Each
operation is the one the CLI already has -- ``foreman token`` and
``foreman notify`` -- on the same store methods and validators, so a token or
a channel made in the browser is the same record a terminal makes.

Errors are the services' (``foreman.services.errors``), so the API answers them in the one
envelope (ADR-0019).
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from .. import __version__
from ..definitions.layers import project_definitions, workspace_definitions
from ..definitions.roles import RoleLoadError
from ..definitions.workflows import WorkflowLoadError
from ..domain.api_tokens import API_TOKEN_SCOPES, ApiTokenError
from ..domain.models import ApiToken, Event, NotificationDelivery, NotificationDestination
from ..notifications.destinations import (
    DESTINATION_KINDS,
    NotificationError,
    add_destination,
)
from ..notifications.policy import ATTENTION, resolve_notification_policy
from ..notifications.transport import TransportError, build_payload, build_transport
from ..runner.discovery import describe_runners
from ..domain.actors import person_actor
from ..domain.people import Person
from ..mutations import authority
from ..store import ForemanStore, database_display
from .actors import PeopleShown, named_person
from .base import visible_projects
from .errors import ActionFailedError, InvalidRequestError, NotFoundError

#: Recorded as the creator of a token made with nobody signed in.
CREATED_BY = "dashboard"


def describe_machine(*, db_path: str, address: str) -> dict[str, Any]:
    """The values of the machine the server runs on."""

    return {
        "database_path": database_display(db_path),
        "version": __version__,
        "address": address.rstrip("/"),
    }


def describe_runner_backends(store: ForemanStore) -> dict[str, Any]:
    """The agent backends found on this machine and the models roles ask for.

    The roles are the ones each project runs with (ADR-0024): the shipped
    roles with the workspace's and then the project's own laid over them,
    read through the definitions layer the engine uses.
    """

    try:
        roles = list(workspace_definitions(store).roles.values())
        for project in store.list_projects():
            roles.extend(project_definitions(store, project.id).roles.values())
    except (RoleLoadError, WorkflowLoadError) as exc:
        raise InvalidRequestError(f"The roles could not be loaded: {exc}") from exc
    return {"runners": describe_runners(roles)}


# ── API tokens ───────────────────────────────────────────────────────────


def _token_payload(
    token: ApiToken, project_names: dict[str, str], people: PeopleShown | None = None
) -> dict[str, Any]:
    return {
        "id": token.id,
        "project_id": token.project_id,
        "project_name": project_names.get(token.project_id, token.project_id),
        "name": token.name,
        "scopes": list(token.scopes),
        "created_by": token.created_by,
        # Whose the work it files is, or nothing: the project's owners.
        "responsible": people.of(token.responsible_id) if people is not None else None,
        "created_at": token.created_at,
        "last_used_at": token.last_used_at,
        "revoked_at": token.revoked_at,
        "active": token.is_active,
    }


def list_tokens(store: ForemanStore, person: Person | None = None) -> dict[str, Any]:
    """The API tokens of the projects the person sees, newest first, secrets never included."""

    projects = visible_projects(store, person)
    names = {project.id: project.name for project in projects}
    tokens = [token for project in projects for token in store.list_api_tokens(project.id)]
    tokens.sort(key=lambda token: (token.created_at, token.id), reverse=True)
    return {
        "tokens": [_token_payload(token, names, PeopleShown(store)) for token in tokens]
        if tokens
        else [],
        "scopes": sorted(API_TOKEN_SCOPES),
    }


def create_token(
    store: ForemanStore,
    project_id: str,
    *,
    name: str,
    scopes: list[str] | None,
    person: Person | None = None,
    responsible: str | None = None,
) -> dict[str, Any]:
    """Mint a token. The payload's ``secret`` is the only time it is ever shown.

    ``responsible`` names (by id or login) the person its filed work is the
    responsibility of; without one it is the owners' (ADR-0050 section 3).

    Tokens are a project's settings: an owner's to change (ADR-0050 section 2).
    """

    project = store.get_project(project_id)
    if project is None:
        raise NotFoundError(f"Project not found: {project_id}")
    authority.require(store, person, project.id, authority.OWNER, to="make an API token")
    if not str(name or "").strip():
        raise InvalidRequestError("A token needs a name.", field="name")
    if scopes is not None and len(scopes) == 0:
        raise InvalidRequestError("Choose at least one scope for the token.", field="scopes")
    named = named_person(store, responsible)
    if named is not None and authority.person_of_project(store, str(named), project.id) is None:
        raise InvalidRequestError(
            "The responsible person must be an owner or a member of the project "
            "who can sign in.",
            field="responsible",
        )
    try:
        token, secret = store.create_api_token(
            project_id=project.id,
            name=name,
            scopes=scopes,
            created_by=person_actor(person.id) if person is not None else CREATED_BY,
            responsible_id=str(named) if named is not None else None,
        )
    except (ApiTokenError, ValueError) as exc:
        raise InvalidRequestError(str(exc), field="name" if "name" in str(exc) else "scopes") from exc
    return {
        **_token_payload(token, {project.id: project.name}, PeopleShown(store)),
        "secret": secret,
    }


def revoke_token(
    store: ForemanStore, token_id: str, person: Person | None = None
) -> dict[str, Any]:
    """Revoke a token (a timestamp, not a delete); revoking twice is harmless."""

    existing = store.get_api_token(token_id)
    if existing is None:
        raise NotFoundError(f"API token not found: {token_id}")
    authority.require(
        store, person, existing.project_id, authority.OWNER, to="revoke an API token"
    )
    token = store.revoke_api_token(existing.id)
    project = store.get_project(existing.project_id)
    names = {existing.project_id: project.name} if project else {}
    return _token_payload(token, names)


# ── Notification channels ────────────────────────────────────────────────


def _channel_payload(destination: NotificationDestination, project_names: dict[str, str]) -> dict[str, Any]:
    return {
        "id": destination.id,
        "project_id": destination.project_id,
        "project_name": project_names.get(destination.project_id, destination.project_id),
        "name": destination.name,
        "kind": destination.kind,
        "target": destination.target,
        "signed": bool(destination.config.get("secret_env")),
        "enabled": destination.enabled,
        "created_at": destination.created_at,
    }


def list_channels(store: ForemanStore, person: Person | None = None) -> dict[str, Any]:
    """The notification destinations of the projects the person sees, oldest first."""

    projects = visible_projects(store, person)
    names = {project.id: project.name for project in projects}
    channels = [
        destination
        for project in projects
        for destination in store.list_notification_destinations(project.id)
    ]
    channels.sort(key=lambda destination: (destination.created_at, destination.id))
    return {
        "channels": [_channel_payload(destination, names) for destination in channels],
        "kinds": list(DESTINATION_KINDS),
    }


def create_channel(
    store: ForemanStore,
    project_id: str,
    *,
    name: str,
    url: str,
    kind: str | None = None,
    headers: dict[str, str] | None = None,
    secret_env: str | None = None,
    person: Person | None = None,
) -> dict[str, Any]:
    """Add a destination to a project, on the validation ``foreman notify add`` uses."""

    project = store.get_project(project_id)
    if project is None:
        raise NotFoundError(f"Project not found: {project_id}")
    authority.require(
        store, person, project.id, authority.OWNER, to="add a notification channel"
    )
    try:
        destination = add_destination(
            store,
            project.id,
            name=name,
            url=url,
            kind=kind,
            headers=headers,
            secret_env=secret_env,
        )
    except (NotificationError, ValueError) as exc:
        message = str(exc)
        field = "name" if "name" in message.lower() else "url" if "target" in message or "URL" in message else None
        raise InvalidRequestError(message, field=field) from exc
    return {
        **_channel_payload(destination, {project.id: project.name}),
        "secret_env": destination.config.get("secret_env"),
        "notification": resolve_notification_policy(project),
    }


def test_channel(
    store: ForemanStore, channel_id: str, person: Person | None = None
) -> dict[str, Any]:
    """Send one test notification to a channel immediately."""

    destination = store.get_notification_destination(channel_id)
    if destination is None:
        raise NotFoundError(f"Notification channel not found: {channel_id}")
    project = store.get_project(destination.project_id)
    if project is None:
        raise NotFoundError(f"Project not found: {destination.project_id}")
    authority.require(
        store, person, destination.project_id, authority.OWNER, to="test a notification channel"
    )
    probe_event = Event(
        id=f"event-{uuid4().hex[:12]}",
        run_id="",
        task_id="",
        project_id=project.id,
        event_type="notification.test",
        payload={"detail": "Test delivery from `foreman notify test`."},
    )
    probe_delivery = NotificationDelivery(
        id=f"ntf-test-{uuid4().hex[:8]}",
        project_id=project.id,
        destination_id=destination.id,
        kind=ATTENTION,
        payload=build_payload(kind=ATTENTION, event=probe_event, project=project, task=None),
    )
    try:
        detail = build_transport(destination).send(destination, probe_delivery)
    except (NotificationError, TransportError) as exc:
        raise ActionFailedError(f"Test delivery to {destination.name} failed: {exc}") from exc
    return {
        "id": destination.id,
        "name": destination.name,
        "kind": destination.kind,
        "target": destination.target,
        "project_id": project.id,
        "project_name": project.name,
        "detail": detail,
        "sent": True,
    }


def delete_channel(
    store: ForemanStore, channel_id: str, person: Person | None = None
) -> dict[str, Any]:
    """Remove a destination and what was queued for it."""

    destination = store.get_notification_destination(channel_id)
    if destination is None:
        raise NotFoundError(f"Notification channel not found: {channel_id}")
    authority.require(
        store, person, destination.project_id, authority.OWNER, to="remove a notification channel"
    )
    store.delete_notification_destination(destination.id)
    return {"id": destination.id, "removed": True}


def _require_project(store: ForemanStore, project_id: str):
    project = store.get_project(project_id)
    if project is None:
        raise NotFoundError(f"Unknown project: {project_id}")
    return project


def project_tokens(store: ForemanStore, project_id: str) -> dict[str, Any]:
    """One project's API tokens in the order they were made, secrets never included."""

    project = _require_project(store, project_id)
    names = {project.id: project.name}
    return {
        "project": {"id": project.id, "name": project.name},
        "tokens": [_token_payload(token, names) for token in store.list_api_tokens(project.id)],
    }


def project_channels(store: ForemanStore, project_id: str) -> dict[str, Any]:
    """One project's notification destinations, its policy and its delivery counts."""

    project = _require_project(store, project_id)
    names = {project.id: project.name}
    return {
        "project": {"id": project.id, "name": project.name},
        "notification": resolve_notification_policy(project),
        "channels": [
            _channel_payload(destination, names)
            for destination in store.list_notification_destinations(project.id)
        ],
        "deliveries": store.count_notification_deliveries(project.id),
    }


def project_deliveries(
    store: ForemanStore, project_id: str, *, status: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    """One project's notification deliveries, newest first."""

    project = _require_project(store, project_id)
    names = {
        destination.id: destination.name
        for destination in store.list_notification_destinations(project.id)
    }
    return {
        "project": {"id": project.id, "name": project.name},
        "deliveries": [
            {
                "id": delivery.id,
                "kind": delivery.kind,
                "status": delivery.status,
                "destination_id": delivery.destination_id,
                "destination_name": names.get(delivery.destination_id, delivery.destination_id),
                "attempts": delivery.attempts,
                "max_attempts": delivery.max_attempts,
                "next_attempt_at": delivery.next_attempt_at,
                "delivered_at": delivery.delivered_at,
                "last_error": delivery.last_error,
            }
            for delivery in store.list_notification_deliveries(
                project.id, status=status, limit=limit
            )
        ],
    }
