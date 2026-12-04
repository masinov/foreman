"""The browser's session: its cookie, and the header against CSRF (ADR-0047 section 3).

The browser holds only a cookie. It is ``HttpOnly`` (no script reads it),
``Secure`` and carries the ``__Host-`` prefix, so no other host or path can
set or receive it and it never travels in the clear. A request that changes
something must also carry :data:`CSRF_HEADER`: a page on another origin cannot
add a header of its own without a preflight this API refuses.

One exception. A browser takes a ``__Host-`` cookie only over HTTPS, and a
dashboard opened as ``http://localhost`` (on the server itself, or through an
SSH or editor port forward) has none. There, and only there, the cookie is
:data:`LOCAL_SESSION_COOKIE`: the same cookie without the prefix and without
``Secure``. It is neither set nor read for a request to any other host name,
so a dashboard reached over a network is signed in to over HTTPS or not at
all.
"""

from __future__ import annotations

from fastapi import Request
from starlette.responses import Response

from ..domain.people import SESSION_LIFETIME, Person
from ..services.errors import ForbiddenError, UnauthenticatedError
from .guard import LOOPBACK_HOSTNAMES, hostname_of

SESSION_COOKIE = "__Host-foreman-session"
#: The session cookie of a dashboard opened over plain http on this machine.
LOCAL_SESSION_COOKIE = "foreman-session"
CSRF_HEADER = "X-Foreman-Csrf"

SIGN_IN_REQUIRED = "Sign in to use the dashboard."


def _plain_http_on_loopback(request: Request) -> bool:
    return (
        request.url.scheme == "http"
        and hostname_of(request.headers.get("host", "")) in LOOPBACK_HOSTNAMES
    )


def presented_session(request: Request) -> str | None:
    """The session cookie's value, if the request carries one."""

    secret = request.cookies.get(SESSION_COOKIE)
    if not secret and _plain_http_on_loopback(request):
        secret = request.cookies.get(LOCAL_SESSION_COOKIE)
    return secret or None


def set_session_cookie(response: Response, request: Request, secret: str) -> None:
    local = _plain_http_on_loopback(request)
    response.set_cookie(
        LOCAL_SESSION_COOKIE if local else SESSION_COOKIE,
        secret,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        path="/",
        secure=not local,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    if _plain_http_on_loopback(request):
        response.delete_cookie(LOCAL_SESSION_COOKIE, path="/", httponly=True, samesite="lax")


def signed_in_person(request: Request) -> Person:
    """The person the access check found for this request."""

    person = getattr(request.state, "person", None)
    if person is None:
        raise UnauthenticatedError(SIGN_IN_REQUIRED)
    return person


def person_in_a_browser(request: Request) -> Person:
    """The signed-in person, when they came with a session and not a token.

    Letting the command line sign in and making a token are done by the person
    themselves: a token cannot make another.
    """

    person = signed_in_person(request)
    if getattr(request.state, "credential", "session") != "session":
        raise ForbiddenError("This is done in the dashboard, signed in: a token cannot do it.")
    return person
