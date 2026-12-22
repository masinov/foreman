"""The people who sign in to this server (ADR-0050).

``foreman user`` works on the server's own machine and needs no sign-in: it
needs the database's address, which only someone on that machine can read. It
is how the first administrator is made, and the way back in when every
administrator is locked out.
"""

from __future__ import annotations

import argparse
import os
import sys

from ..api.runtime import DEFAULT_DASHBOARD_HOST, DEFAULT_DASHBOARD_PORT
from ..engine.control import default_command_requester
from ..mutations import people as changes
from ..mutations.base import MutationError
from ..services.people import link_path, list_people
from ..store import ForemanStore
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    print_json,
    print_lines,
    read_or_print,
    resolve_db_path_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client

DASHBOARD_URL_ENV = "FOREMAN_DASHBOARD_URL"


def _dashboard_url(args: argparse.Namespace) -> str:
    chosen = getattr(args, "dashboard_url", None) or os.environ.get(DASHBOARD_URL_ENV)
    return (chosen or f"http://{DEFAULT_DASHBOARD_HOST}:{DEFAULT_DASHBOARD_PORT}").rstrip("/")


def _link_lines(args: argparse.Namespace, issued: changes.IssuedLink) -> list[str]:
    return [
        "",
        f"  {_dashboard_url(args)}{link_path(issued.secret)}",
        "",
        f"This link sets the password of {issued.person.login}. It works once, until "
        f"{issued.link.expires_at}, and is not stored: give it to them now.",
    ]


def _change(args: argparse.Namespace, operation):
    """Run ``operation(store)``; print a refusal and return ``None``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return None
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            return operation(store)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return None


def _state(person: dict) -> str:
    words = ["administrator"] if person["is_administrator"] else []
    if person["disabled"]:
        words.append("disabled")
    elif not person["has_password"]:
        words.append("no password yet")
    return ", ".join(words) or "active"


def handle_user_add(args: argparse.Namespace) -> int:
    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(
                "/people",
                {
                    "login": args.login,
                    "name": args.name or args.login,
                    "is_administrator": bool(args.administrator),
                },
            )
        )
        if result is None:
            return 1
        person = result["person"]
        base_url = (getattr(args, "dashboard_url", None) or client.server).rstrip("/")
        print_lines(
            "Person added",
            f"Login: {person['login']} | {person['name']}"
            + (" | administrator" if person["is_administrator"] else ""),
            "",
            f"  {base_url}{result['link_path']}",
            "",
            f"This link sets the password of {person['login']}. It works once, until "
            f"{result['expires_at']}, and is not stored: give it to them now.",
        )
        return 0

    issued = _change(
        args,
        lambda store: changes.add_person(
            store,
            login=args.login,
            name=args.name or args.login,
            administrator=args.administrator,
            actor=default_command_requester(),
        ),
    )
    if issued is None:
        return 1
    print_lines(
        "Person added",
        f"Login: {issued.person.login} | {issued.person.name}"
        + (" | administrator" if issued.person.is_administrator else ""),
        *_link_lines(args, issued),
    )
    return 0


def handle_user_reset(args: argparse.Namespace) -> int:
    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(f"/people/{quote_segment(args.login)}/reset-password", {})
        )
        if result is None:
            return 1
        person = result["person"]
        base_url = (getattr(args, "dashboard_url", None) or client.server).rstrip("/")
        print_lines(
            f"Password reset for {person['login']}: their sessions are ended, and the "
            "password they had works until the link is used.",
            "",
            f"  {base_url}{result['link_path']}",
            "",
            f"This link sets the password of {person['login']}. It works once, until "
            f"{result['expires_at']}, and is not stored: give it to them now.",
        )
        return 0

    issued = _change(
        args,
        lambda store: changes.reset_password(
            store, args.login, actor=default_command_requester()
        ),
    )
    if issued is None:
        return 1
    print_lines(
        f"Password reset for {issued.person.login}: their sessions are ended, and the "
        "password they had works until the link is used.",
        *_link_lines(args, issued),
    )
    return 0


def handle_user_list(args: argparse.Namespace) -> int:
    listing = read_or_print(args, list_people, api_read=lambda api: api.get("/people"))
    if listing is None:
        return 1
    if args.as_json:
        print_json(listing)
        return 0
    lines = ["People"]
    if not listing["people"]:
        lines.append(
            "- none. Add the first administrator: "
            '`foreman user add <login> --name "<name>" --administrator`'
        )
    for person in listing["people"]:
        lines.append(f"- {person['login']} | {person['name']} | {_state(person)}")
    print_lines(*lines)
    return 0


def _handle_simple(
    args: argparse.Namespace,
    operation,
    done: str,
    *,
    api_path: str | None = None,
    api_body: dict | None = None,
) -> int:
    if api_path is not None:
        client = resolve_api_client(args)
        if client is not None:
            result = api_call_or_print(
                lambda: client.post(f"/people/{quote_segment(args.login)}/{api_path}", api_body or {})
            )
            if result is None:
                return 1
            print_lines(f"{result['person']['login']}: {done}")
            return 0
    person = _change(args, lambda store: operation(store, args.login))
    if person is None:
        return 1
    print_lines(f"{person.login}: {done}")
    return 0


def handle_user_disable(args: argparse.Namespace) -> int:
    return _handle_simple(
        args,
        changes.disable_person,
        "disabled. They cannot sign in, and their sessions are ended.",
        api_path="disable",
    )


def handle_user_enable(args: argparse.Namespace) -> int:
    return _handle_simple(
        args,
        changes.enable_person,
        "enabled. They can sign in again.",
        api_path="enable",
    )


def handle_user_administrator(args: argparse.Namespace) -> int:
    return _handle_simple(
        args,
        lambda store, login: changes.set_administrator(store, login, not args.remove),
        "no longer an administrator." if args.remove else "an administrator.",
        api_path="administrator",
        api_body={"is_administrator": not args.remove},
    )


def register_user(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman user` to the parser."""

    user_parser = subparsers.add_parser(
        "user",
        help="Manage the people who sign in to this server.",
    )
    user_commands = user_parser.add_subparsers(dest="user_command")
    user_parser.set_defaults(handler=None, command_path="user")
    db_help = f"The server's database. {DB_OPTION_NOTE}"
    url_help = (
        "The address people open the dashboard at, for the link "
        f"(default: ${DASHBOARD_URL_ENV}, else http://{DEFAULT_DASHBOARD_HOST}:{DEFAULT_DASHBOARD_PORT})."
    )

    add = user_commands.add_parser(
        "add", help="Add a person and print the one-time link that sets their password."
    )
    add.add_argument("login", help="What they sign in with: lower-case letters, digits, . - _")
    add.add_argument("--name", help="The name they are shown by (default: the login).")
    add.add_argument(
        "--administrator",
        action="store_true",
        help="Make them an administrator: they manage accounts and reach every project.",
    )
    add.add_argument("--dashboard-url", help=url_help)
    add_db_option(add, help_text=db_help)
    set_handler(add, handle_user_add, "user add")

    listing = user_commands.add_parser("list", help="List the people of this server.")
    add_json_option(listing)
    add_db_option(listing, help_text=db_help)
    set_handler(listing, handle_user_list, "user list")

    reset = user_commands.add_parser(
        "reset", help="End a person's sessions and print a new one-time link for their password."
    )
    reset.add_argument("login")
    reset.add_argument("--dashboard-url", help=url_help)
    add_db_option(reset, help_text=db_help)
    set_handler(reset, handle_user_reset, "user reset")

    disable = user_commands.add_parser(
        "disable", help="Stop a person signing in and end their sessions. Records keep their name."
    )
    disable.add_argument("login")
    add_db_option(disable, help_text=db_help)
    set_handler(disable, handle_user_disable, "user disable")

    enable = user_commands.add_parser("enable", help="Let a disabled person sign in again.")
    enable.add_argument("login")
    add_db_option(enable, help_text=db_help)
    set_handler(enable, handle_user_enable, "user enable")

    administrator = user_commands.add_parser(
        "administrator", help="Make a person an administrator, or with --remove stop them being one."
    )
    administrator.add_argument("login")
    administrator.add_argument("--remove", action="store_true")
    add_db_option(administrator, help_text=db_help)
    set_handler(administrator, handle_user_administrator, "user administrator")
