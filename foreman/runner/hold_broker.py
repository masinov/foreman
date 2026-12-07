"""Where an agent's ``foreman resource hold`` asks for a resource (ADR-0051 decision 9, R3).

An agent runs out of the database's reach (FOR-101) and, on a worker,
without the worker's credentials. So the process that runs the agent opens
a small HTTP endpoint on the loopback address for the length of the step,
with a secret of its own, and gives the agent both in its environment
(``FOREMAN_HOLD_URL``, ``FOREMAN_HOLD_TOKEN``). ``foreman resource hold``
talks to it; it can do nothing but ask for, renew, give back and stop
waiting for a resource on the step's own task.

What answers depends on where the step runs:

- **the engine** answers from the database (``foreman.engine.command_holds``,
  with a store of the broker's own);
- **a worker** passes each call to the server, with its step's credential
  (``/worker/steps/{id}/holds/{action}``), which answers the same way.

When the step ends the broker closes, and gives back every hold it granted
that its command did not.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

logger = logging.getLogger(__name__)

#: The variables an agent's process is given.
HOLD_URL_ENV = "FOREMAN_HOLD_URL"
HOLD_TOKEN_ENV = "FOREMAN_HOLD_TOKEN"

#: What a command may ask (as ``foreman.engine.command_holds.ACTIONS``).
ACTIONS: tuple[str, ...] = ("ask", "renew", "give-back", "leave")
_MAX_BODY_BYTES = 64 * 1024

#: Answers one action: ``(action, body) -> answer``. Raises to refuse.
HoldBackend = Callable[[str, dict[str, Any]], dict[str, Any]]


class HoldBroker:
    """A loopback endpoint for one step's ``foreman resource hold`` commands."""

    def __init__(self, backend: HoldBackend, *, host: str = "127.0.0.1") -> None:
        self.backend = backend
        self.token = secrets.token_urlsafe(24)
        #: The holds granted and not yet given back, by id.
        self._open: set[str] = set()
        self._lock = threading.Lock()
        broker = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base's name
                logger.debug("hold broker: " + format, *args)

            def do_POST(self) -> None:  # noqa: N802 - the base's name
                broker._serve(self)

        self._server = ThreadingHTTPServer((host, 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="foreman-hold-broker", daemon=True
        )
        self._closed = False

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def env(self) -> dict[str, str]:
        """What the agent's process is given to reach this broker."""

        return {HOLD_URL_ENV: self.url, HOLD_TOKEN_ENV: self.token}

    def start(self) -> "HoldBroker":
        self._thread.start()
        return self

    def __enter__(self) -> "HoldBroker":
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Stop answering, and give back the holds the step's commands left."""

        if self._closed:
            return
        self._closed = True
        self._server.shutdown()
        self._server.server_close()
        with self._lock:
            left = sorted(self._open)
            self._open.clear()
        for hold_id in left:
            try:
                self.backend("give-back", {"hold_id": hold_id, "ended": "step_ended"})
            except Exception as exc:  # noqa: BLE001 - it lapses within a minute anyway
                logger.warning("A command's hold was not given back at the step's end: %s", exc)

    def answer(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """One action, as the endpoint answers it (also called directly in tests)."""

        if action not in ACTIONS:
            raise ValueError(f"Unknown action {action!r}.")
        answer = self.backend(action, body)
        hold_id = str(body.get("hold_id") or answer.get("hold_id") or "")
        with self._lock:
            if action == "ask" and answer.get("state") == "held" and hold_id:
                self._open.add(hold_id)
            elif action == "give-back" or (action == "renew" and answer.get("held") is False):
                self._open.discard(hold_id)
        return answer

    def _serve(self, handler: BaseHTTPRequestHandler) -> None:
        presented = handler.headers.get("Authorization", "")
        expected = f"Bearer {self.token}"
        if not hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
            _reply(handler, 401, {"error": "This hold endpoint's secret was not given."})
            return
        action = handler.path.strip("/").split("?", 1)[0]
        if action not in ACTIONS:
            _reply(handler, 404, {"error": f"No action {action!r}."})
            return
        try:
            length = int(handler.headers.get("Content-Length") or 0)
            if length > _MAX_BODY_BYTES:
                _reply(handler, 413, {"error": "The request is too large."})
                return
            body = json.loads(handler.rfile.read(length).decode("utf-8") or "{}") if length else {}
            if not isinstance(body, dict):
                raise ValueError("The request is not a JSON object.")
        except (ValueError, UnicodeDecodeError) as exc:
            _reply(handler, 400, {"error": str(exc)})
            return
        try:
            answer = self.answer(action, body)
        except Exception as exc:  # noqa: BLE001 - every failure is told to the command
            logger.warning("A command's %s was not answered: %s", action, exc)
            _reply(handler, 502, {"error": f"Foreman could not answer: {exc}"})
            return
        _reply(handler, 200, answer)


def _reply(handler: BaseHTTPRequestHandler, status: int, body: dict[str, Any]) -> None:
    data = json.dumps(body).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)
