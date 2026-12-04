"""A dashboard a test can call as a signed-in person (ADR-0050).

Every dashboard route needs a session, and a request that changes something
needs the CSRF header. A test about something else gets both from
``signed_in_dashboard_app``: the app, wrapped so each request carries the
cookie of a session made for the test and the header. Tests of sign-in itself
(``test_sign_in.py``) use ``create_dashboard_app`` and send their own.
"""

from __future__ import annotations

from typing import Any

from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER, SESSION_COOKIE
from foreman.mutations import people
from foreman.store import ForemanStore

TEST_LOGIN = "tester"
TEST_PASSWORD = "a long test password"


def add_signed_in_person(
    database: str, *, login: str = TEST_LOGIN, administrator: bool = True
) -> str:
    """Add a person with a password and return the secret of a session of theirs."""

    with ForemanStore(database) as store:
        if store.get_person_by_login(login) is None:
            issued = people.add_person(
                store, login=login, name=login.title(), administrator=administrator, actor="tests"
            )
            return people.set_password_with_link(store, issued.secret, TEST_PASSWORD).secret
        return people.sign_in(store, login, TEST_PASSWORD).secret


class SignedIn:
    """An ASGI app whose every request is a signed-in person's."""

    def __init__(self, app: Any, secret: str) -> None:
        self._app = app
        self._cookie = f"{SESSION_COOKIE}={secret}".encode("latin-1")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._app, name)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            headers = list(scope.get("headers") or [])
            names = {name for name, _ in headers}
            if b"cookie" not in names:
                headers.append((b"cookie", self._cookie))
            if CSRF_HEADER.lower().encode() not in names:
                headers.append((CSRF_HEADER.lower().encode(), b"1"))
            scope = {**scope, "headers": headers}
        await self._app(scope, receive, send)


def signed_in_dashboard_app(database: str, **options: Any) -> SignedIn:
    """``create_dashboard_app``, called by an administrator who is signed in."""

    app = create_dashboard_app(str(database), **options)
    return SignedIn(app, add_signed_in_person(str(database)))
