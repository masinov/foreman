"""Adding people, their passwords, and signing in and out (ADR-0050).

The CLI (``foreman user``) and the API both change people through these
functions, so the rules hold on either: a login is unique, the server always
has an administrator who can sign in, a disabled person's sessions end, and a
password is set only through a one-time link.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from ..domain.people import (
    MAX_FAILED_SIGN_INS,
    PASSWORD_LINK_LIFETIME,
    SESSION_LIFETIME,
    SESSION_TOUCH_INTERVAL,
    SIGN_IN_LOCK,
    PasswordLink,
    PeopleError,
    Person,
    ProjectMember,
    Session,
    clean_login,
    clean_name,
    hash_password,
    hash_secret,
    instant_of,
    instant_text,
    mint_secret,
    password_matches,
    password_needs_rehash,
)
from ..store import INTEGRITY_ERRORS, ForemanStore
from .base import MutationError

Clock = Callable[[], datetime]

#: One answer for a wrong login, a wrong password, a person with no password
#: yet and a disabled person: sign-in never says which logins exist.
SIGN_IN_REFUSED = "The login or the password is wrong."


class SignInRefused(MutationError):
    """Sign-in did not succeed. The message is safe to show."""


class LinkRefused(MutationError):
    """A one-time link that is used, expired or unknown."""


@dataclass(frozen=True)
class IssuedLink:
    """A one-time link just made. ``secret`` exists only here."""

    person: Person
    link: PasswordLink
    secret: str


@dataclass(frozen=True)
class SignedIn:
    """A session just started. ``secret`` is the cookie's value and exists only here."""

    person: Person
    session: Session
    secret: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _person_or_refuse(store: ForemanStore, login: str) -> Person:
    person = store.get_person_by_login((login or "").strip())
    if person is None:
        raise MutationError(f"There is no person with the login {login!r}.")
    return person


def _issue_link(store: ForemanStore, person: Person, *, actor: str, now: datetime) -> IssuedLink:
    secret = mint_secret()
    link = store.save_password_link(
        PasswordLink(
            id=f"link-{uuid4().hex[:12]}",
            person_id=person.id,
            token_hash=hash_secret(secret),
            created_by=actor,
            created_at=instant_text(now),
            expires_at=instant_text(now + PASSWORD_LINK_LIFETIME),
        )
    )
    return IssuedLink(person=person, link=link, secret=secret)


def _own_projects_without_owner(
    store: ForemanStore, person: Person, *, actor: str, moment: datetime
) -> None:
    """Make an administrator the owner of every project nobody owns.

    The projects that existed before anyone could sign in are the first
    administrator's (ADR-0050 section 3). After that a project gets its owner
    when it is made, so there is nothing left for a later administrator.
    """

    for project_id in store.list_projects_without_owner():
        store.set_project_member(
            ProjectMember(
                project_id=project_id,
                person_id=person.id,
                role="owner",
                added_by=actor,
                added_at=instant_text(moment),
            )
        )


def add_person(
    store: ForemanStore,
    *,
    login: str,
    name: str,
    administrator: bool = False,
    actor: str,
    now: Clock = _utc_now,
) -> IssuedLink:
    """Add a person and return the one-time link that sets their password."""

    try:
        cleaned_login = clean_login(login)
        cleaned_name = clean_name(name)
    except PeopleError as exc:
        raise MutationError(str(exc)) from exc
    moment = now()
    with store.atomic():
        if store.get_person_by_login(cleaned_login) is not None:
            raise MutationError(f"The login {cleaned_login!r} is taken.")
        try:
            person = store.save_person(
                Person(
                    id=f"person-{uuid4().hex[:12]}",
                    login=cleaned_login,
                    name=cleaned_name,
                    is_administrator=bool(administrator),
                    created_by=actor,
                    created_at=instant_text(moment),
                )
            )
        except INTEGRITY_ERRORS as exc:
            raise MutationError(f"The login {cleaned_login!r} is taken.") from exc
        if person.is_administrator:
            _own_projects_without_owner(store, person, actor=actor, moment=moment)
        return _issue_link(store, person, actor=actor, now=moment)


def reset_password(
    store: ForemanStore, login: str, *, actor: str, now: Clock = _utc_now
) -> IssuedLink:
    """Return a new one-time link for a person, and end their sessions.

    The password they have keeps working until the link is used, so a reset
    made by mistake locks nobody out.
    """

    moment = now()
    with store.atomic():
        person = _person_or_refuse(store, login)
        if person.is_disabled:
            raise MutationError(
                f"{person.login} is disabled. Enable them first (`foreman user enable {person.login}`)."
            )
        store.end_sessions_of(person.id, instant_text(moment))
        return _issue_link(store, person, actor=actor, now=moment)


def disable_person(store: ForemanStore, login: str, *, now: Clock = _utc_now) -> Person:
    """Disable a person: they cannot sign in, and their sessions end."""

    moment = instant_text(now())
    with store.atomic():
        person = _person_or_refuse(store, login)
        if person.is_disabled:
            return person
        if person.is_administrator and store.count_active_administrators() <= 1:
            raise MutationError(
                f"{person.login} is the only administrator who can sign in. "
                "Make another person an administrator first."
            )
        owned = store.projects_only_owned_by(person.id)
        if owned:
            raise MutationError(
                f"{person.login} is the only owner of {', '.join(owned)}. "
                "Make another person an owner there first."
            )
        store.set_person_disabled(person.id, moment)
        store.end_sessions_of(person.id, moment)
        return store.get_person(person.id) or person


def enable_person(store: ForemanStore, login: str) -> Person:
    """Let a disabled person sign in again, with the password they had."""

    with store.atomic():
        person = _person_or_refuse(store, login)
        if person.is_disabled:
            store.set_person_disabled(person.id, None)
        return store.get_person(person.id) or person


def set_administrator(
    store: ForemanStore, login: str, administrator: bool, *, actor: str = ""
) -> Person:
    """Make a person an administrator, or stop them being one."""

    with store.atomic():
        person = _person_or_refuse(store, login)
        if person.is_administrator == bool(administrator):
            return person
        if (
            not administrator
            and not person.is_disabled
            and store.count_active_administrators() <= 1
        ):
            raise MutationError(
                f"{person.login} is the only administrator who can sign in. "
                "Make another person an administrator first."
            )
        store.set_person_administrator(person.id, bool(administrator))
        if administrator and not person.is_disabled:
            _own_projects_without_owner(
                store, person, actor=actor, moment=datetime.now(timezone.utc)
            )
        return store.get_person(person.id) or person


def person_of_link(store: ForemanStore, secret: str, *, now: Clock = _utc_now) -> Person:
    """Who a one-time link is for, while it can still be used."""

    link = store.find_usable_password_link(hash_secret(secret), instant_text(now()))
    person = store.get_person(link.person_id) if link is not None else None
    if person is None or person.is_disabled:
        raise LinkRefused(
            "This link has been used or has expired. Ask an administrator for a new one."
        )
    return person


def _start_session(store: ForemanStore, person: Person, moment: datetime) -> SignedIn:
    secret = mint_secret()
    session = store.save_session(
        Session(
            id=f"session-{uuid4().hex[:12]}",
            person_id=person.id,
            token_hash=hash_secret(secret),
            created_at=instant_text(moment),
            last_seen_at=instant_text(moment),
            expires_at=instant_text(moment + SESSION_LIFETIME),
        )
    )
    return SignedIn(person=person, session=session, secret=secret)


def set_password_with_link(
    store: ForemanStore, secret: str, password: str, *, now: Clock = _utc_now
) -> SignedIn:
    """Set the password a one-time link is for, and sign that person in.

    The link works once. Every other session of the person ends: whoever
    held the old password is out.
    """

    try:
        password_hash = hash_password(password)
    except PeopleError as exc:
        raise MutationError(str(exc)) from exc
    moment = now()
    with store.atomic():
        person = person_of_link(store, secret, now=lambda: moment)
        link = store.find_usable_password_link(hash_secret(secret), instant_text(moment))
        if link is None or not store.use_password_link(link.id, instant_text(moment)):
            raise LinkRefused(
                "This link has been used or has expired. Ask an administrator for a new one."
            )
        store.set_person_password(person.id, password_hash)
        store.end_sessions_of(person.id, instant_text(moment))
        return _start_session(store, store.get_person(person.id) or person, moment)


def sign_in(
    store: ForemanStore, login: str, password: str, *, now: Clock = _utc_now
) -> SignedIn:
    """Start a session for a login and its password, or refuse without saying which was wrong."""

    moment = now()
    person = store.get_person_by_login((login or "").strip())
    locked = (
        person is not None
        and person.failed_sign_ins >= MAX_FAILED_SIGN_INS
        and person.last_failed_sign_in_at is not None
        and instant_of(person.last_failed_sign_in_at) + SIGN_IN_LOCK > moment
    )
    # Verified even when nothing can match, so every refusal takes as long.
    matched = password_matches(person.password_hash if person else "", password)
    if locked:
        raise SignInRefused(
            "Too many wrong passwords for this login. Wait 15 minutes and try again, "
            "or ask an administrator to reset the password."
        )
    if person is None or person.is_disabled or not matched:
        if person is not None and not person.is_disabled:
            store.record_failed_sign_in(person.id, instant_text(moment))
        raise SignInRefused(SIGN_IN_REFUSED)
    if person.failed_sign_ins:
        store.clear_failed_sign_ins(person.id)
    if password_needs_rehash(person.password_hash):
        store.set_person_password(person.id, hash_password(password))
    return _start_session(store, person, moment)


def sign_out(store: ForemanStore, secret: str, *, now: Clock = _utc_now) -> None:
    """End the session a cookie's value names. Unknown values are ignored."""

    if secret:
        store.end_session(hash_secret(secret), instant_text(now()))


def person_of_session(
    store: ForemanStore, secret: str | None, *, now: Clock = _utc_now
) -> Person | None:
    """Who a session cookie's value signs in, or ``None``.

    Using a session keeps it alive: its last use and its expiry move forward,
    written at most once in ``SESSION_TOUCH_INTERVAL``.
    """

    if not secret:
        return None
    moment = now()
    found = store.find_live_session(hash_secret(secret), instant_text(moment))
    if found is None:
        return None
    session, person = found
    if instant_of(session.last_seen_at) + SESSION_TOUCH_INTERVAL < moment:
        store.touch_session(
            session.id,
            last_seen_at=instant_text(moment),
            expires_at=instant_text(moment + SESSION_LIFETIME),
        )
    return person
