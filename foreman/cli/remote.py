"""Speaking to a Foreman server's HTTP API from the command line (ADR-0047 §2, ADR-0050 §5).

When a person has signed in with ``foreman login`` (or supplies ``FOREMAN_TOKEN``),
and has not asked for a local database (``--db``, ``FOREMAN_DATABASE_URL`` or
``FOREMAN_DB``), commands talk to the server's ``/api/v1`` routes instead of
opening Postgres directly. The server enforces every role, visibility and
host-level rule in one place, so the command line runs from any machine with
no database address.

An agent's worktree under ``.foreman/`` and a manager session never use the
terminal's sign-in file (ADR-0050 §5).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from ..api.runtime import DEFAULT_DASHBOARD_HOST, DEFAULT_DASHBOARD_PORT
from ..domain.credentials import CredentialsError, read_credentials
from ..domain.settings import DATABASE_ENV, DATABASE_URL_ENV
from ..manager.proposals import MANAGER_SESSION_HEADER, manager_session, manager_turn
from ..repo.scaffold import inside_runtime_dir
from ..worker.http import ServerRefused, call_server

#: Environment variables a script or CI job may set instead of ``foreman login``.
TOKEN_ENV = "FOREMAN_TOKEN"
SERVER_ENV = "FOREMAN_SERVER"
DASHBOARD_URL_ENV = "FOREMAN_DASHBOARD_URL"

_API = "/api/v1"
_T = TypeVar("_T")

__all__ = [
    "ApiClient",
    "DASHBOARD_URL_ENV",
    "SERVER_ENV",
    "ServerRefused",
    "TOKEN_ENV",
    "api_call_or_print",
    "call_server",
    "open_sse_stream",
    "print_api_error",
    "quote_segment",
    "resolve_api_client",
]


def quote_segment(value: str) -> str:
    """Percent-encode one path segment (a task key, login, resource name or id)."""

    return urllib.parse.quote(str(value), safe="")


def _encode_query(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    pairs: list[tuple[str, str]] = []
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            pairs.append((key, "true" if value else "false"))
        elif isinstance(value, (list, tuple)):
            for item in value:
                if item is not None:
                    pairs.append((key, str(item)))
        else:
            pairs.append((key, str(value)))
    if not pairs:
        return ""
    return "?" + urllib.parse.urlencode(pairs)


def open_sse_stream(
    server: str,
    path: str,
    *,
    token: str | None = None,
    timeout: float = 30.0,
) -> Iterator[tuple[str | None, str | None, dict[str, Any]]]:
    """Read one SSE stream from ``server``, yielding ``(event_id, event_name, payload)``."""

    headers = {"Accept": "text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(  # noqa: S310 - the address is the operator's own server
        f"{server}{_API}{path}", headers=headers, method="GET"
    )
    try:
        response = urllib.request.urlopen(request, timeout=timeout)  # noqa: S310
    except urllib.error.HTTPError as exc:
        try:
            answer = json.loads(exc.read().decode("utf-8") or "{}")
        except ValueError:
            answer = {}
        raise ServerRefused(
            str(answer.get("error") or f"The server answered {exc.code}."),
            status=exc.code,
            code=str(answer.get("code") or ""),
        ) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ServerRefused(f"The server at {server} could not be reached: {exc}") from exc

    with response:
        event_id: str | None = None
        event_name: str | None = None
        data_lines: list[str] = []
        for raw_line in response:
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                if data_lines:
                    raw_data = "\n".join(data_lines)
                    try:
                        payload = json.loads(raw_data)
                    except ValueError:
                        payload = {}
                    if isinstance(payload, dict):
                        yield (event_id, event_name, payload)
                event_id = None
                event_name = None
                data_lines = []
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "id":
                event_id = value
            elif field == "event":
                event_name = value
            elif field == "data":
                data_lines.append(value)


@dataclass(frozen=True)
class ApiClient:
    """One signed-in terminal's handle to a Foreman server's ``/api/v1`` routes."""

    server: str
    token: str
    #: The project whose manager session this terminal is, said with every request.
    manager_of: str | None = None

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        query = _encode_query(params)
        said = {"marks": {MANAGER_SESSION_HEADER: self.manager_of}} if self.manager_of else {}
        return call_server(
            self.server, method, f"{path}{query}", body, token=self.token, timeout=timeout, **said
        )

    def get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> Any:
        return self.request("GET", path, params=params, timeout=timeout)

    def post(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        params: Mapping[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        return self.request("POST", path, params=params, body=body if body is not None else {}, timeout=timeout)

    def patch(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> Any:
        return self.request("PATCH", path, body=body if body is not None else {}, timeout=timeout)

    def put(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> Any:
        return self.request("PUT", path, body=body if body is not None else {}, timeout=timeout)

    def delete(
        self,
        path: str,
        *,
        timeout: float = 30.0,
    ) -> Any:
        return self.request("DELETE", path, timeout=timeout)

    def stream_sse(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> Iterator[tuple[str | None, str | None, dict[str, Any]]]:
        query = _encode_query(params)
        return open_sse_stream(self.server, f"{path}{query}", token=self.token, timeout=timeout)


def _default_server(saved_server: str = "") -> str:
    chosen = (
        os.environ.get(SERVER_ENV)
        or saved_server
        or os.environ.get(DASHBOARD_URL_ENV)
        or f"http://{DEFAULT_DASHBOARD_HOST}:{DEFAULT_DASHBOARD_PORT}"
    )
    return chosen.strip().rstrip("/")


def resolve_api_client(args: argparse.Namespace) -> ApiClient | None:
    """Return an :class:`ApiClient` when this command should speak the API, else ``None``.

    Explicit database arguments or variables (``--db``, ``FOREMAN_DATABASE_URL``,
    ``FOREMAN_DB``) always choose direct database mode. A turn of the
    dashboard's manager and task worktrees under ``.foreman/`` never use the
    user's sign-in file. A terminal a person marked as their manager's session
    (``foreman manager shell``) does, and says so with every request: the server
    then lets it read and propose, and nothing else.
    """

    if getattr(args, "db", None):
        return None
    if (os.environ.get(DATABASE_URL_ENV) or "").strip():
        return None
    if (os.environ.get(DATABASE_ENV) or "").strip():
        return None
    manager_of = manager_session()
    if manager_turn() is not None:
        return None

    if inside_runtime_dir(Path.cwd()):
        return None

    env_token = (os.environ.get(TOKEN_ENV) or "").strip()
    if env_token:
        saved = None
        try:
            saved = read_credentials()
        except CredentialsError:
            saved = None
        return ApiClient(
            server=_default_server(saved.server if saved is not None else ""),
            token=env_token,
            manager_of=manager_of,
        )

    saved = read_credentials()
    if saved is None:
        return None
    return ApiClient(server=_default_server(saved.server), token=saved.token, manager_of=manager_of)


def print_api_error(exc: ServerRefused) -> None:
    """Write a server refusal to stderr, with a re-sign-in hint on HTTP 401."""

    if exc.status == 401:
        print(f"{exc} Run `foreman login` again.", file=sys.stderr)
    else:
        print(str(exc), file=sys.stderr)


def api_call_or_print(call: Callable[[], _T]) -> _T | None:
    """Run one API call; print any :class:`ServerRefused` and return ``None``."""

    try:
        return call()
    except ServerRefused as exc:
        print_api_error(exc)
        return None
