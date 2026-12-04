"""Signing the command line in and out (ADR-0050 section 5, ADR-0047 section 3).

``foreman login`` asks the server for a device code (RFC 8628), shows the
address and the short code to approve it with in a signed-in browser, and
waits for its token. The token is kept for this person at this machine
(``foreman.domain.credentials``); from then on a command acts as them.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import time

from ..api.runtime import DEFAULT_DASHBOARD_HOST, DEFAULT_DASHBOARD_PORT
from ..domain.credentials import (
    Credentials,
    credentials_path,
    read_credentials,
    remove_credentials,
    write_credentials,
)
from ..worker.http import ServerRefused, call_server
from .common import print_lines, set_handler

DASHBOARD_URL_ENV = "FOREMAN_DASHBOARD_URL"

__all__ = ["ServerRefused", "call_server"]


def _server(args: argparse.Namespace) -> str:
    chosen = getattr(args, "server", None) or os.environ.get(DASHBOARD_URL_ENV)
    if not chosen:
        saved = read_credentials()
        chosen = saved.server if saved is not None and saved.server else None
    return (chosen or f"http://{DEFAULT_DASHBOARD_HOST}:{DEFAULT_DASHBOARD_PORT}").rstrip("/")


def handle_login(args: argparse.Namespace) -> int:
    server = _server(args)
    name = args.name or f"Command line on {socket.gethostname()}"
    try:
        started = call_server(server, "POST", "/auth/device", {"client_name": name})
    except ServerRefused as exc:
        print(f"Sign-in could not start: {exc}", file=sys.stderr)
        return 1
    print_lines(
        "To sign in, open this address in a browser where you are signed in to Foreman:",
        "",
        f"  {server}{started['verification_path_complete']}",
        "",
        f"and approve the code {started['user_code']}.",
        "Waiting for the approval...",
    )
    deadline = time.monotonic() + float(started.get("expires_in", 600))
    interval = max(1.0, float(started.get("interval", 3)))
    while True:
        if time.monotonic() >= deadline:
            print("The code expired before it was approved. Run `foreman login` again.", file=sys.stderr)
            return 1
        time.sleep(interval)
        try:
            granted = call_server(
                server, "POST", "/auth/device/token", {"device_code": started["device_code"]}
            )
        except ServerRefused as exc:
            if exc.code == "authorization_pending":
                continue
            print(f"Sign-in did not succeed: {exc}", file=sys.stderr)
            return 1
        break
    path = write_credentials(
        Credentials(server=server, token=granted["access_token"], login=granted.get("login", ""))
    )
    print_lines(
        f"Signed in as {granted.get('name') or granted.get('login')} ({granted.get('login')}).",
        f"The sign-in is kept in {path}. `foreman logout` ends it.",
    )
    return 0


def handle_logout(args: argparse.Namespace) -> int:
    saved = read_credentials()
    if saved is None:
        print_lines("The command line is not signed in.")
        return 0
    ended = True
    try:
        call_server(saved.server or _server(args), "POST", "/auth/sign-out", {}, token=saved.token)
    except ServerRefused as exc:
        # An expired or revoked token is already ended; anything else is said.
        ended = exc.status == 401
        if not ended:
            print(
                f"The server did not end the sign-in ({exc}). It is removed from this machine; "
                "revoke it in the dashboard (Workspace settings, Your tokens).",
                file=sys.stderr,
            )
    remove_credentials()
    print_lines("Signed out." if ended else "Signed out on this machine.")
    return 0


def handle_whoami(args: argparse.Namespace) -> int:
    saved = read_credentials()
    if saved is None:
        print_lines(
            "The command line is not signed in. `foreman login` signs it in.",
            "On the server's own machine a command acts as the server until then.",
        )
        return 1
    try:
        session = call_server(saved.server, "GET", "/session", token=saved.token)
    except ServerRefused as exc:
        print(f"The sign-in in {credentials_path()} is not accepted: {exc}", file=sys.stderr)
        print("Run `foreman login` again.", file=sys.stderr)
        return 1
    role = "administrator" if session.get("is_administrator") else "person"
    print_lines(
        f"{session.get('name')} ({session.get('login')}), {role}",
        f"Server: {saved.server}",
    )
    return 0


def register_session(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman login`, `logout` and `whoami` to the parser."""

    server_help = (
        "The server's address "
        f"(default: ${DASHBOARD_URL_ENV}, else http://{DEFAULT_DASHBOARD_HOST}:{DEFAULT_DASHBOARD_PORT})."
    )
    login = subparsers.add_parser(
        "login", help="Sign the command line in: approve a code in a signed-in browser."
    )
    login.add_argument("--server", help=server_help)
    login.add_argument("--name", help="What this sign-in is called in your list of tokens.")
    set_handler(login, handle_login, "login")

    logout = subparsers.add_parser("logout", help="End the command line's sign-in.")
    logout.add_argument("--server", help=server_help)
    set_handler(logout, handle_logout, "logout")

    whoami = subparsers.add_parser("whoami", help="Say who the command line is signed in as.")
    set_handler(whoami, handle_whoami, "whoami")
