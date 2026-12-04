"""One request to a Foreman server's API."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from ..domain.errors import ForemanError

_API = "/api/v1"


class ServerRefused(ForemanError):
    """The server refused a request, or could not be reached. The message says why.

    ``status`` is the HTTP status, or 0 when no answer came.
    """

    def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code

    @property
    def unreachable(self) -> bool:
        """No answer, or the server's own failure: worth trying again."""

        return self.status == 0 or self.status >= 500


def call_server(
    server: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    *,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """One request to a Foreman server's API; its JSON answer, or ``ServerRefused``."""

    headers = {"Accept": "application/json", "X-Foreman-Csrf": "1"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(  # noqa: S310 - the address is the operator's own server
        f"{server}{_API}{path}", data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8") or "{}")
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
