"""What a router needs from the dashboard it is mounted on."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import json
from typing import Any, TypeVar

from fastapi import Request

from .guard import is_json_content_type
from ..services import Services
from ..services.errors import InvalidRequestError
from ..store import ForemanStore

_T = TypeVar("_T")

#: Where the API is served. The first is current; the rest are older paths
#: that still answer.
API_PREFIXES: tuple[str, ...] = ("/api/v1", "/api")


@contextmanager
def open_store(db_path: str) -> Iterator[ForemanStore]:
    """Open a short-lived store for one request.

    On Postgres the stores of all requests borrow from one pool for the
    process (closed when the dashboard stops), so a request opens no pool of
    its own and starts no worker thread.

    The schema is initialized once in ``create_dashboard_app``; per-request
    stores only open a connection so requests never race each other through
    the migration runner.
    """

    store = ForemanStore(db_path, shared_pool=True)
    try:
        yield store
    finally:
        store.close()


def encode_sse_message(
    payload: dict[str, Any],
    *,
    event_id: str | None = None,
    event_name: str | None = None,
) -> bytes:
    chunks: list[str] = []
    if event_id:
        chunks.append(f"id: {event_id}")
    if event_name:
        chunks.append(f"event: {event_name}")
    for line in json.dumps(payload).splitlines():
        chunks.append(f"data: {line}")
    chunks.append("")
    chunks.append("")
    return "\n".join(chunks).encode("utf-8")


async def read_json_body(request: Request) -> dict[str, Any]:
    body = await request.body()
    if not body:
        return {}
    if not is_json_content_type(request.headers.get("content-type")):
        # A declared JSON body is what forces a browser to preflight a
        # cross-origin request; see foreman/api/guard.py.
        raise InvalidRequestError("Content-Type must be application/json")
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise InvalidRequestError("Invalid JSON") from exc
    if not isinstance(data, dict):
        raise InvalidRequestError("JSON object required")
    return data


class DashboardForbiddenError(Exception):
    """Raised when a route is disabled by the dashboard's security policy."""


MAX_EVENTS_PAGE_LIMIT = 500

#: The most items one page of a list route returns, and what it returns when
#: the caller does not say.
MAX_PAGE_LIMIT = 200
DEFAULT_PAGE_LIMIT = 50


def split_values(values: list[str]) -> list[str]:
    """Flatten a query parameter given as repeats, as commas, or both.

    ``?status=active&status=planned`` and ``?status=active,planned`` are the
    same request. Blank pieces are dropped and order is kept.
    """

    return [piece for value in values for piece in (p.strip() for p in value.split(",")) if piece]


TOKEN_HEADER = "X-Foreman-Token"


def presented_token(request: Request) -> str | None:
    """Return the token a request presents, from header or query string.

    The header forms serve fetch calls; the ``token`` query parameter exists
    for ``EventSource``, which cannot set headers, so it is honoured on GET
    requests only. A token in a URL reaches logs and history, and no
    state-changing route needs one there.
    """

    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    header_token = request.headers.get(TOKEN_HEADER)
    if header_token:
        return header_token.strip()
    query_token = request.query_params.get("token") if request.method == "GET" else None
    if query_token:
        return query_token.strip()
    return None


@dataclass(frozen=True)
class ApiContext:
    """One dashboard's database and policy, as its routes see them."""

    db_path: str
    manager_enabled: bool
    #: True when a dashboard token protects the API, so a session is a token holder.
    auth_required: bool = False

    def with_api(self, callback: Callable[[Services], _T]) -> _T:
        """Run ``callback`` with a service over a store opened for this request."""

        with open_store(self.db_path) as store:
            return callback(Services(store))

    def with_store(self, callback: Callable[[ForemanStore], _T]) -> _T:
        """Run ``callback`` with a store opened for this request."""

        with open_store(self.db_path) as store:
            return callback(store)

    def require_manager(self) -> None:
        """Refuse a manager-chat route when the manager is disabled."""

        if not self.manager_enabled:
            raise DashboardForbiddenError(
                "The manager chat is disabled on non-loopback binds. Bind the dashboard "
                "to localhost or start it with --allow-remote-manager."
            )
