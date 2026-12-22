"""A project's owners and members (ADR-0050 section 2).

``foreman member`` works on the server's own machine and needs no sign-in,
like ``foreman user``: it is how a project gets an owner when the one it had
cannot act.
"""

from __future__ import annotations

import argparse
import sys

from ..mutations.base import MutationError
from ..services import Services
from ..store import ForemanStore
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    cli_mutations,
    print_json,
    print_lines,
    read_or_print,
    resolve_db_path_or_print,
    resolve_project_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client


def handle_member_list(args: argparse.Namespace) -> int:
    listing = read_or_print(
        args,
        lambda store: Services(store).members.list_members(args.project_id),
        api_read=lambda api: api.get(f"/projects/{quote_segment(args.project_id)}/members"),
    )
    if listing is None:
        return 1
    if getattr(args, "as_json", False):
        print_json(listing)
        return 0
    if not listing["members"]:
        print_lines(
            "People of this project: none.",
            "An administrator reaches it. Add an owner: "
            f"`foreman member add {args.project_id} <login> --owner`",
        )
        return 0
    print_lines(
        "People of this project",
        *(
            f"- {member['login']} | {member['name']} | {member['role']}"
            + (" | disabled" if member["disabled"] else "")
            for member in listing["members"]
        ),
    )
    return 0


def _change(args: argparse.Namespace, operation, done: str) -> int:
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        person = store.get_person_by_login(args.login)
        if person is None:
            print(f"There is no person with the login {args.login!r}.", file=sys.stderr)
            return 1
        try:
            operation(cli_mutations(store), project, person)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print_lines(f"{person.login}: {done} {project.name}.")
    return 0


def handle_member_add(args: argparse.Namespace) -> int:
    role = "owner" if args.owner else "member"
    client = resolve_api_client(args)
    if client is not None:
        res = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(args.project_id)}/members",
                {"login": args.login, "role": role},
            )
        )
        if res is None:
            return 1
        print_lines(f"{args.login}: {'an owner' if args.owner else 'a member'} of {args.project_id}.")
        return 0
    return _change(
        args,
        lambda changes, project, person: changes.add_member(project, person.login, role),
        f"{'an owner' if args.owner else 'a member'} of",
    )


def handle_member_role(args: argparse.Namespace) -> int:
    client = resolve_api_client(args)
    if client is not None:
        res = api_call_or_print(
            lambda: client.patch(
                f"/projects/{quote_segment(args.project_id)}/members/{quote_segment(args.login)}",
                {"role": args.role},
            )
        )
        if res is None:
            return 1
        print_lines(
            f"{args.login}: now {'an owner' if args.role == 'owner' else 'a member'} of {args.project_id}."
        )
        return 0
    return _change(
        args,
        lambda changes, project, person: changes.set_member_role(project, person.id, args.role),
        f"now {'an owner' if args.role == 'owner' else 'a member'} of",
    )


def handle_member_remove(args: argparse.Namespace) -> int:
    client = resolve_api_client(args)
    if client is not None:
        res = api_call_or_print(
            lambda: client.delete(
                f"/projects/{quote_segment(args.project_id)}/members/{quote_segment(args.login)}"
            )
        )
        if res is None:
            return 1
        print_lines(f"{args.login}: removed from {args.project_id}.")
        return 0
    return _change(
        args,
        lambda changes, project, person: changes.remove_member(project, person.id),
        "removed from",
    )


def register_member(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman member` to the parser."""

    member_parser = subparsers.add_parser(
        "member", help="Manage a project's owners and members."
    )
    commands = member_parser.add_subparsers(dest="member_command")
    member_parser.set_defaults(handler=None, command_path="member")
    db_help = f"The server's database. {DB_OPTION_NOTE}"

    listing = commands.add_parser("list", help="List a project's owners and members.")
    listing.add_argument("project_id")
    add_json_option(listing)
    add_db_option(listing, help_text=db_help)
    set_handler(listing, handle_member_list, "member list")

    add = commands.add_parser("add", help="Add a person to a project.")
    add.add_argument("project_id")
    add.add_argument("login")
    add.add_argument(
        "--owner",
        action="store_true",
        help="Make them an owner: they manage the project's people and settings.",
    )
    add_db_option(add, help_text=db_help)
    set_handler(add, handle_member_add, "member add")

    role = commands.add_parser("role", help="Make a person of a project its owner or its member.")
    role.add_argument("project_id")
    role.add_argument("login")
    role.add_argument("role", choices=("owner", "member"))
    add_db_option(role, help_text=db_help)
    set_handler(role, handle_member_role, "member role")

    remove = commands.add_parser("remove", help="Remove a person from a project.")
    remove.add_argument("project_id")
    remove.add_argument("login")
    add_db_option(remove, help_text=db_help)
    set_handler(remove, handle_member_remove, "member remove")


__all__ = ["register_member"]
