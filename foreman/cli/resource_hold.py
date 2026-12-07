"""``foreman resource hold NAME -- COMMAND``: run one command while holding a resource (ADR-0051 R3).

For an agent's step that needs a resource only in short bursts: the
resource is held while the command runs and is free in between. The
command asks the process that runs its step (the engine, or a worker) at
the address in ``FOREMAN_HOLD_URL`` (``foreman.runner.hold_broker``); outside
a step Foreman runs there is none, and the command says so.

- It waits its turn, first come first served, up to ``--wait-seconds``,
  saying once what it waits for.
- It runs the command, renewing the hold, and gives it back when the
  command ends. At ``--limit-seconds`` the command is ended (its whole
  process group) and the hold given back.
- A refusal (the step holds another resource and would have to wait for
  this one) is printed with its reason, and the command is not run.

Exit status: the command's own; 124 when it outlived its limit; 125 when
its hold was lost (not renewed) and it was ended; 3 when refused; 75 when
its turn did not come within ``--wait-seconds``; 2 when there is nobody to
ask.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any, TextIO

from ..domain.resources import (
    COMMAND_HOLD_DEFAULT_LIMIT_SECONDS,
    COMMAND_HOLD_DEFAULT_WAIT_SECONDS,
    COMMAND_HOLD_LEASE_SECONDS,
    COMMAND_HOLD_RENEW_SECONDS,
)
from ..runner.hold_broker import HOLD_TOKEN_ENV, HOLD_URL_ENV
from ..runner.process import ManagedProcess, popen_kwargs

EXIT_LIMIT = 124
EXIT_LOST = 125
EXIT_REFUSED = 3
EXIT_NOT_IN_TURN = 75
EXIT_NOBODY_TO_ASK = 2

#: How often a waiting command asks again.
ASK_AGAIN_SECONDS = 2.0
#: How long an ended command is given to stop before it is killed.
GRACE_SECONDS = 5.0

Call = Callable[[str, dict[str, Any]], dict[str, Any]]


class HoldUnavailable(Exception):
    """The step's broker could not be reached, or refused the request."""


def broker_call(url: str, token: str, *, timeout: float = 30.0) -> Call:
    """A call to the step's broker: ``(action, body) -> answer``."""

    def call(action: str, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - the loopback address the step was given
            f"{url.rstrip('/')}/{action}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                return json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            try:
                said = json.loads(exc.read().decode("utf-8") or "{}").get("error")
            except ValueError:
                said = None
            raise HoldUnavailable(said or f"The step's broker answered {exc.code}.") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise HoldUnavailable(f"The step's broker at {url} could not be reached: {exc}") from exc

    return call


def _say(out: TextIO, text: str) -> None:
    print(f"foreman resource hold: {text}", file=out, flush=True)


class _Interrupted(Exception):
    pass


def run_held(
    name: str,
    command: Sequence[str],
    *,
    call: Call,
    wait_seconds: float = COMMAND_HOLD_DEFAULT_WAIT_SECONDS,
    limit_seconds: float = COMMAND_HOLD_DEFAULT_LIMIT_SECONDS,
    out: TextIO = sys.stderr,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    ask_again_seconds: float = ASK_AGAIN_SECONDS,
    cwd: str | None = None,
) -> int:
    """Wait for the resource, run ``command`` while holding it, give it back; the exit status."""

    command_text = shlex.join(command)
    asked_at = clock()
    said_wait = ""
    while True:
        try:
            answer = call(
                "ask", {"name": name, "limit_seconds": limit_seconds, "command": command_text}
            )
        except HoldUnavailable as exc:
            _say(out, str(exc))
            return EXIT_NOBODY_TO_ASK
        state = answer.get("state")
        if state == "held":
            break
        if state == "unheld":
            _say(out, str(answer.get("reason") or "the command runs without a hold."))
            code, _ended = _run(command, None, call, limit_seconds, clock, sleep, out, cwd)
            return code
        if state == "refused":
            _say(out, str(answer.get("reason") or "refused."))
            return EXIT_REFUSED
        reason = str(answer.get("reason") or "it is taken")
        if reason != said_wait:
            _say(out, f"waiting for {name}: {reason}.")
            said_wait = reason
        waited = clock() - asked_at
        if waited >= wait_seconds:
            try:
                call("leave", {"name": name, "waited_seconds": round(waited, 1)})
            except HoldUnavailable:
                pass
            _say(
                out,
                f"{name} did not come free within {wait_seconds:g}s; the command was not run. "
                "Try again later, or with a longer --wait-seconds.",
            )
            return EXIT_NOT_IN_TURN
        sleep(min(ask_again_seconds, max(0.05, wait_seconds - waited)))
    hold_id = str(answer["hold_id"])
    limit = float(answer.get("limit_seconds") or limit_seconds)
    waited = answer.get("waited_seconds")
    _say(
        out,
        f"holding {name} (limit {limit:g}s"
        + (f", after waiting {waited}s" if said_wait and waited is not None else "")
        + f"): {command_text}",
    )
    code, ended = _run(
        command,
        {"hold_id": hold_id, "renew_seconds": float(answer.get("renew_seconds") or COMMAND_HOLD_RENEW_SECONDS)},
        call,
        limit,
        clock,
        sleep,
        out,
        cwd,
    )
    if ended == "limit":
        _say(out, f"the command outlived its limit of {limit:g}s and was ended; {name} is given back.")
    elif ended == "lost":
        _say(out, f"the hold of {name} was lost, and the command was ended.")
    else:
        _say(out, f"{name} is given back.")
    return code


def _run(
    command: Sequence[str],
    hold: dict[str, Any] | None,
    call: Call,
    limit: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    out: TextIO,
    cwd: str | None,
) -> tuple[int, str]:
    """Run the command to its end or its limit, renewing the hold; its status and how it ended."""

    started = clock()
    ended = "done"
    code: int | None = None
    kwargs = popen_kwargs(cwd=cwd or os.getcwd())
    for stream in ("stdin", "stdout", "stderr"):
        kwargs.pop(stream, None)
    for text_option in ("encoding", "errors", "bufsize"):
        kwargs.pop(text_option, None)
    try:
        proc = subprocess.Popen(list(command), **kwargs)  # noqa: S603 - the agent's own command
    except OSError as exc:
        _say(out, f"the command could not be started: {exc}")
        if hold is not None:
            _give_back(call, hold["hold_id"], "done", 127, 0.0)
        return 127, "done"
    managed = ManagedProcess(proc, name="held-command", pump=False)
    previous = _on_termination()
    renew_every = float(hold["renew_seconds"]) if hold else 0.0
    next_renew = started + renew_every
    failed_renewals = 0
    try:
        while True:
            code = managed.wait(timeout=0.2)
            if code is not None:
                break
            now = clock()
            if now - started >= limit:
                ended = "limit"
                break
            if hold is not None and now >= next_renew:
                next_renew = now + renew_every
                try:
                    renewed = call("renew", {"hold_id": hold["hold_id"]})
                    failed_renewals = 0
                    if not renewed.get("held"):
                        ended = "lost"
                        break
                except HoldUnavailable as exc:
                    failed_renewals += 1
                    if failed_renewals * renew_every >= COMMAND_HOLD_LEASE_SECONDS * 0.75:
                        _say(out, f"the hold could not be renewed: {exc}")
                        ended = "lost"
                        break
    except (_Interrupted, KeyboardInterrupt):
        ended = "interrupted"
    finally:
        _restore_termination(previous)
        if code is None:
            managed.terminate(grace_seconds=GRACE_SECONDS)
            code = proc.returncode if proc.returncode is not None else -1
        managed.close()
        if hold is not None:
            _give_back(call, hold["hold_id"], ended, code, clock() - started)
    if ended == "limit":
        return EXIT_LIMIT, ended
    if ended == "lost":
        return EXIT_LOST, ended
    if ended == "interrupted":
        return 130, ended
    return int(code), ended


def _give_back(call: Call, hold_id: str, ended: str, code: int | None, held: float) -> None:
    try:
        call(
            "give-back",
            {"hold_id": hold_id, "ended": ended, "exit_code": code, "held_seconds": round(held, 1)},
        )
    except HoldUnavailable:
        # Not renewed, it lapses within a minute.
        pass


def _on_termination() -> Any:
    """A SIGTERM ends the command and gives the hold back, as Ctrl-C does."""

    if os.name == "nt":
        return None

    def _raise(_signum: int, _frame: Any) -> None:
        raise _Interrupted()

    try:
        return signal.signal(signal.SIGTERM, _raise)
    except ValueError:  # not the main thread
        return None


def _restore_termination(previous: Any) -> None:
    if previous is not None:
        try:
            signal.signal(signal.SIGTERM, previous)
        except ValueError:
            pass


def handle_resource_hold(args: argparse.Namespace) -> int:
    rest = list(args.hold_command or [])
    # Options may come after the name too: everything up to `--` is Foreman's.
    if "--" in rest:
        cut = rest.index("--")
        options, command = rest[:cut], rest[cut + 1 :]
    else:
        options, command = [], rest
    if options:
        late = argparse.ArgumentParser(prog="foreman resource hold", add_help=False)
        late.add_argument("--wait-seconds", type=float, default=args.wait_seconds)
        late.add_argument("--limit-seconds", type=float, default=args.limit_seconds)
        parsed, unknown = late.parse_known_args(options)
        if unknown:
            print(f"Unknown options before `--`: {' '.join(unknown)}.", file=sys.stderr)
            return EXIT_NOBODY_TO_ASK
        args.wait_seconds, args.limit_seconds = parsed.wait_seconds, parsed.limit_seconds
    if not command:
        print("Name the command to run after `--`: foreman resource hold NAME -- COMMAND.", file=sys.stderr)
        return EXIT_NOBODY_TO_ASK
    url = os.environ.get(HOLD_URL_ENV, "").strip()
    token = os.environ.get(HOLD_TOKEN_ENV, "").strip()
    if not url or not token:
        print(
            "foreman resource hold runs inside a step Foreman runs: this process has no "
            f"{HOLD_URL_ENV} to ask. Outside a step, nothing is held for a command.",
            file=sys.stderr,
        )
        return EXIT_NOBODY_TO_ASK
    return run_held(
        args.name,
        command,
        call=broker_call(url, token),
        wait_seconds=float(args.wait_seconds),
        limit_seconds=float(args.limit_seconds),
    )


def add_hold_parser(commands: argparse._SubParsersAction, set_handler: Callable[..., Any]) -> None:
    """Add ``foreman resource hold`` to ``foreman resource``."""

    hold = commands.add_parser(
        "hold",
        help="Inside a step: run one command while holding a resource, then give it back.",
        description=(
            "Run COMMAND while holding the resource NAME, for a step that needs it only in "
            "short bursts. Waits its turn (first come, first served), ends the command at its "
            "time limit, and is refused when the step holds another resource and would have "
            "to wait for this one."
        ),
    )
    hold.add_argument("name", help="The resource, by the name the project knows it by.")
    hold.add_argument(
        "--wait-seconds",
        type=float,
        default=COMMAND_HOLD_DEFAULT_WAIT_SECONDS,
        help=f"How long to wait for its turn (default {int(COMMAND_HOLD_DEFAULT_WAIT_SECONDS)}).",
    )
    hold.add_argument(
        "--limit-seconds",
        type=float,
        default=COMMAND_HOLD_DEFAULT_LIMIT_SECONDS,
        help=(
            "The command's time limit: it is ended there and the resource given back "
            f"(default {int(COMMAND_HOLD_DEFAULT_LIMIT_SECONDS)})."
        ),
    )
    hold.add_argument("hold_command", nargs=argparse.REMAINDER, help="-- then the command to run.")
    set_handler(hold, handle_resource_hold, "resource hold")
