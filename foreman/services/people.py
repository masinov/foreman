"""People and sign-in, as the API and the CLI show them (ADR-0050).

The rules are ``foreman.mutations.people``'s; this module turns its refusals
into the services' errors and its records into payloads. A payload never
carries a password hash or a secret's hash.
"""

from __future__ import annotations

from typing import Any

from ..domain.actors import person_actor
from ..domain.people import Person
from ..mutations import people as changes
from ..mutations.base import MutationError
from ..store import ForemanStore
from .errors import ForbiddenError, InvalidRequestError, NotFoundError, UnauthenticatedError

#: Where a one-time link opens, under the dashboard's address.
SET_PASSWORD_PATH = "/dashboard/set-password/"


def person_payload(person: Person) -> dict[str, Any]:
    return {
        "id": person.id,
        "login": person.login,
        "name": person.name,
        "is_administrator": person.is_administrator,
        "disabled": person.is_disabled,
        "disabled_at": person.disabled_at,
        "has_password": person.has_password,
        "created_at": person.created_at,
        "created_by": person.created_by,
    }


def describe_session(person: Person) -> dict[str, Any]:
    """Who is signed in. ``identity_provider`` is ``None``: accounts are Foreman's own."""

    return {
        "authentication": "account",
        "person_id": person.id,
        "login": person.login,
        "name": person.name,
        "is_administrator": person.is_administrator,
        "can_sign_out": True,
        "identity_provider": None,
    }


def actor_of(person: Person) -> str:
    """How a record names a person who acted (ADR-0050 section 4)."""

    return person_actor(person.id)


def link_path(secret: str) -> str:
    return f"{SET_PASSWORD_PATH}{secret}"


def _link_payload(issued: changes.IssuedLink) -> dict[str, Any]:
    return {
        "person": person_payload(issued.person),
        "link_path": link_path(issued.secret),
        "expires_at": issued.link.expires_at,
    }


def require_administrator(person: Person) -> None:
    if not person.is_administrator:
        raise ForbiddenError("Only an administrator manages accounts.")


def list_people(store: ForemanStore) -> dict[str, Any]:
    return {"people": [person_payload(person) for person in store.list_people()]}


def add_person(
    store: ForemanStore, *, login: str, name: str, administrator: bool, actor: str
) -> dict[str, Any]:
    try:
        issued = changes.add_person(
            store, login=login, name=name, administrator=administrator, actor=actor
        )
    except MutationError as exc:
        raise InvalidRequestError(str(exc)) from exc
    return _link_payload(issued)


def _person_by_id(store: ForemanStore, person_id: str) -> Person:
    person = store.get_person(person_id)
    if person is None:
        raise NotFoundError(f"There is no person {person_id}.")
    return person


def reset_password(store: ForemanStore, person_id: str, *, actor: str) -> dict[str, Any]:
    person = _person_by_id(store, person_id)
    try:
        return _link_payload(changes.reset_password(store, person.login, actor=actor))
    except MutationError as exc:
        raise InvalidRequestError(str(exc)) from exc


def set_disabled(store: ForemanStore, person_id: str, disabled: bool) -> dict[str, Any]:
    person = _person_by_id(store, person_id)
    try:
        changed = (
            changes.disable_person(store, person.login)
            if disabled
            else changes.enable_person(store, person.login)
        )
    except MutationError as exc:
        raise InvalidRequestError(str(exc)) from exc
    return {"person": person_payload(changed)}


def set_administrator(
    store: ForemanStore, person_id: str, administrator: bool, *, actor: str = ""
) -> dict[str, Any]:
    person = _person_by_id(store, person_id)
    try:
        changed = changes.set_administrator(store, person.login, administrator, actor=actor)
    except MutationError as exc:
        raise InvalidRequestError(str(exc)) from exc
    return {"person": person_payload(changed)}


def sign_in(store: ForemanStore, login: str, password: str) -> changes.SignedIn:
    try:
        return changes.sign_in(store, login, password)
    except changes.SignInRefused as exc:
        raise UnauthenticatedError(str(exc)) from exc


def describe_link(store: ForemanStore, secret: str) -> dict[str, Any]:
    """Who a one-time link is for, so its page can say whose password it sets."""

    try:
        person = changes.person_of_link(store, secret)
    except changes.LinkRefused as exc:
        raise NotFoundError(str(exc)) from exc
    return {"login": person.login, "name": person.name, "has_password": person.has_password}


def set_password_with_link(store: ForemanStore, secret: str, password: str) -> changes.SignedIn:
    try:
        return changes.set_password_with_link(store, secret, password)
    except changes.LinkRefused as exc:
        raise NotFoundError(str(exc)) from exc
    except MutationError as exc:
        raise InvalidRequestError(str(exc), field="password") from exc
