"""People and sign-in, as the API and the CLI show them (ADR-0050).

The rules are ``foreman.mutations.people``'s; this module turns its refusals
into the services' errors and its records into payloads. A payload never
carries a password hash or a secret's hash.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..domain.actors import person_actor
from ..domain.people import DEVICE_POLL_SECONDS, Person, PersonalToken, instant_of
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
    person = store.get_person(person_id) or store.get_person_by_login(person_id)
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


# --- A person's tokens ---------------------------------------------------------

#: Where a person approves the command line's sign-in, under the dashboard's address.
DEVICE_PATH = "/dashboard/device"


def token_payload(token: PersonalToken) -> dict[str, Any]:
    return {
        "id": token.id,
        "name": token.name,
        "kind": token.kind,
        "created_at": token.created_at,
        "expires_at": token.expires_at,
        "last_used_at": token.last_used_at,
        "revoked_at": token.revoked_at,
        # By the server's clock, so a page does not work it out by its own.
        "expired": instant_of(token.expires_at) <= datetime.now(timezone.utc),
        "active": token.revoked_at is None
        and instant_of(token.expires_at) > datetime.now(timezone.utc),
    }


def list_tokens(store: ForemanStore, person: Person) -> dict[str, Any]:
    """A person's own tokens: a script's, and the command line's sign-ins."""

    return {"tokens": [token_payload(token) for token in store.list_personal_tokens(person.id)]}


def create_token(
    store: ForemanStore, person: Person, *, name: str, expires_in_days: int | None
) -> dict[str, Any]:
    """Make a token. ``secret`` is in this answer and nowhere after it."""

    try:
        issued = changes.create_personal_token(
            store, person, name=name, expires_in_days=expires_in_days
        )
    except changes.TokenRefused as exc:
        raise InvalidRequestError(str(exc), field=exc.field) from exc
    return {**token_payload(issued.token), "secret": issued.secret}


def revoke_token(store: ForemanStore, person: Person, token_id: str) -> dict[str, Any]:
    try:
        return token_payload(changes.revoke_personal_token(store, person, token_id))
    except MutationError as exc:
        raise NotFoundError(str(exc)) from exc


# --- The command line's sign-in --------------------------------------------------


def start_device_sign_in(store: ForemanStore, *, client_name: str) -> dict[str, Any]:
    try:
        started = changes.start_device_sign_in(store, client_name=client_name)
    except MutationError as exc:
        raise InvalidRequestError(str(exc)) from exc
    code = started.code
    return {
        "device_code": started.device_code,
        "user_code": code.user_code,
        "verification_path": DEVICE_PATH,
        "verification_path_complete": f"{DEVICE_PATH}?code={code.user_code}",
        "expires_in": int((instant_of(code.expires_at) - instant_of(code.created_at)).total_seconds()),
        "interval": DEVICE_POLL_SECONDS,
    }


def describe_device(store: ForemanStore, user_code: str) -> dict[str, Any]:
    """What a person is asked to approve."""

    try:
        code = changes.waiting_device(store, user_code)
    except changes.DeviceRefused as exc:
        raise NotFoundError(str(exc)) from exc
    return {
        "user_code": code.user_code,
        "client_name": code.client_name,
        "created_at": code.created_at,
        "expires_at": code.expires_at,
    }


def answer_device(
    store: ForemanStore, user_code: str, person: Person, *, approve: bool
) -> dict[str, Any]:
    try:
        code = changes.answer_device(store, user_code, person, approve=approve)
    except changes.DeviceRefused as exc:
        raise NotFoundError(str(exc)) from exc
    return {"user_code": code.user_code, "approved": approve}
