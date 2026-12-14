"""The browser's session: its cookie, and the header against CSRF (ADR-0047 section 3).

The browser holds only a cookie. It is ``HttpOnly`` (no script reads it),
``Secure`` and carries the ``__Host-`` prefix, so no other host or path can
set or receive it and it never travels in the clear. A request that changes
something must also carry :data:`CSRF_HEADER`: a page on another origin cannot
add a header of its own without a preflight this API refuses.

One exception. A browser takes a ``__Host-`` cookie only over HTTPS, and a
dashboard opened over plain http has none. Over plain http to
``localhost`` (the server itself, or an SSH or editor port forward), and to a
host name the server's operator named as a plain-http host (a server reached
over a VPN or a private network with no certificate; ``--plain-http-host``,
see docs/adr/new-plain-http-sign-in.md), the cookie is
:data:`PLAIN_SESSION_COOKIE`: the same cookie without the prefix and without
``Secure``. It is neither set nor read for a request to any other host name,
or over HTTPS, so a dashboard reached at any other address is signed in to
over HTTPS or not at all.
"""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import Request
from starlette.responses import Response

from ..domain.people import SESSION_LIFETIME, Person
from ..services.errors import ForbiddenError, UnauthenticatedError
from .guard import LOOPBACK_HOSTNAMES, hostname_of

SESSION_COOKIE = "__Host-foreman-session"
#: The session cookie of a dashboard opened over plain http, on this machine or
#: at a host name named as a plain-http host.
PLAIN_SESSION_COOKIE = "foreman-session"
CSRF_HEADER = "X-Foreman-Csrf"

SIGN_IN_REQUIRED = "Sign in to use the dashboard."


#: The environment variable that names the plain-http hosts, separated by
#: commas: read by ``foreman dashboard`` when no ``--plain-http-host`` is given
#: (a service's ``server.env``) and by the reload factory.
PLAIN_HTTP_HOSTS_VARIABLE = "FOREMAN_DASHBOARD_PLAIN_HTTP_HOSTS"


def parse_plain_http_hosts(values: Iterable[str]) -> frozenset[str]:
    """The plain-http host names in ``values``, lowercase and without a port.

    Each value is one host name or IP address, or several separated by commas.
    A URL, a path or a wildcard is refused with :class:`ValueError`: the
    setting names the exact names a browser is pointed at, nothing broader.
    """

    hosts: set[str] = set()
    for value in values:
        for entry in value.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if "/" in entry or "*" in entry or "@" in entry:
                raise ValueError(
                    f"A plain-http host is a host name or an IP address, like 10.20.30.40 or "
                    f"foreman.lan, not {entry!r}."
                )
            name = hostname_of(entry)
            if name in {"0.0.0.0", "::"}:
                raise ValueError(f"A plain-http host is the address a browser opens, not {entry!r}.")
            hosts.add(name)
    return frozenset(hosts)


def plain_http_hosts_of(request: Request) -> frozenset[str]:
    """The host names, besides this machine's, signed in to over plain http."""

    return getattr(request.app.state, "plain_http_hosts", frozenset())


def _plain_http_allowed(request: Request) -> bool:
    if request.url.scheme != "http":
        return False
    hostname = hostname_of(request.headers.get("host", ""))
    return hostname in LOOPBACK_HOSTNAMES or hostname in plain_http_hosts_of(request)


def presented_session(request: Request) -> str | None:
    """The session cookie's value, if the request carries one."""

    secret = request.cookies.get(SESSION_COOKIE)
    if not secret and _plain_http_allowed(request):
        secret = request.cookies.get(PLAIN_SESSION_COOKIE)
    return secret or None


def set_session_cookie(response: Response, request: Request, secret: str) -> None:
    plain = _plain_http_allowed(request)
    response.set_cookie(
        PLAIN_SESSION_COOKIE if plain else SESSION_COOKIE,
        secret,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        path="/",
        secure=not plain,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    if _plain_http_allowed(request):
        response.delete_cookie(PLAIN_SESSION_COOKIE, path="/", httponly=True, samesite="lax")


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
