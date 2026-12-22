"""API tokens other systems use to file work."""

from __future__ import annotations

import argparse
import sys

from ..domain.api_tokens import API_TOKEN_SCOPES, ApiTokenError
from ..mutations.authority import person_of_project
from ..services.access import project_tokens
from ..store import ForemanStore
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    person_named,
    print_json,
    print_lines,
    read_or_print,
    resolve_db_path_or_print,
    resolve_project_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client


def handle_token_create(args: argparse.Namespace) -> int:
    """Handle ``foreman token create``."""

    client = resolve_api_client(args)
    if client is not None:
        body: dict[str, object] = {"name": args.name}
        if args.scope:
            body["scopes"] = list(args.scope)
        if args.responsible:
            body["responsible"] = args.responsible
        created = api_call_or_print(
            lambda: client.post(f"/projects/{quote_segment(args.project_id)}/tokens", body)
        )
        if created is None:
            return 1
        print_lines(
            "API token created",
            f"Project: {created['project_id']} | {created.get('project_name', created['project_id'])}",
            f"Token: {created['id']} | {created['name']}",
            f"Scopes: {', '.join(created['scopes'])}",
            "",
            f"  {created['secret']}",
            "",
            "This secret is shown once and is not stored — only its SHA-256 is.",
            "Copy it now; if it is lost, revoke this token and create another.",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        responsible_id = None
        if args.responsible:
            named = person_named(store, args.responsible)
            if person_of_project(store, named, project.id) is None:
                print(
                    f"{args.responsible} is not an owner or a member of {project.name} "
                    "who can sign in.",
                    file=sys.stderr,
                )
                return 1
            responsible_id = named
        try:
            token, secret = store.create_api_token(
                project_id=project.id,
                name=args.name,
                scopes=args.scope or None,
                responsible_id=responsible_id,
            )
        except (ApiTokenError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1

    print_lines(
        "API token created",
        f"Project: {project.id} | {project.name}",
        f"Token: {token.id} | {token.name}",
        f"Scopes: {', '.join(token.scopes)}",
        "",
        f"  {secret}",
        "",
        "This secret is shown once and is not stored — only its SHA-256 is.",
        "Copy it now; if it is lost, revoke this token and create another.",
    )
    return 0


def handle_token_list(args: argparse.Namespace) -> int:
    """Handle ``foreman token list``."""

    listing = read_or_print(
        args,
        lambda store: project_tokens(store, args.project_id),
        api_read=lambda api: api.get(f"/projects/{quote_segment(args.project_id)}/tokens"),
    )
    if listing is None:
        return 1
    if args.as_json:
        print_json(listing)
        return 0

    project = listing["project"]
    lines = [
        "API tokens",
        f"Project: {project['id']} | {project['name']}",
    ]
    if not listing["tokens"]:
        lines.append("- none")
    for token in listing["tokens"]:
        state = "active" if token["active"] else f"revoked {token['revoked_at']}"
        lines.append(f"- {token['id']} | {token['name']} | {state}")
        lines.append(
            f"  scopes={', '.join(token['scopes'])} | created={token['created_at']}"
            f" | last_used={token['last_used_at'] or 'never'}"
        )
    print_lines(*lines)
    return 0

def handle_token_revoke(args: argparse.Namespace) -> int:
    """Handle ``foreman token revoke``."""

    client = resolve_api_client(args)
    if client is not None:
        token = api_call_or_print(
            lambda: client.post(f"/tokens/{quote_segment(args.token_id)}/revoke", {})
        )
        if token is None:
            return 1
        print_lines(
            "API token revoked",
            f"Project: {token['project_id']} | {token.get('project_name', token['project_id'])}",
            f"Token: {token['id']} | {token['name']}",
            f"Revoked: {token['revoked_at']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        token = store.get_api_token(args.token_id)
        # Scoped to the named project so a mistyped id cannot revoke another
        # project's credential.
        if token is None or token.project_id != project.id:
            print(
                f"Unknown API token for project {project.id}: {args.token_id}",
                file=sys.stderr,
            )
            return 1
        already_revoked = not token.is_active
        token = store.revoke_api_token(token.id)

    print_lines(
        "API token already revoked" if already_revoked else "API token revoked",
        f"Project: {project.id} | {project.name}",
        f"Token: {token.id} | {token.name}",
        f"Revoked: {token.revoked_at}",
    )
    return 0


def register_token(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman token` to the parser."""

    token_parser = subparsers.add_parser(
        "token",
        help="Manage the project API tokens other systems use to file work.",
    )
    token_commands = token_parser.add_subparsers(dest="token_command")
    token_parser.set_defaults(handler=None, command_path="token")

    token_create = token_commands.add_parser(
        "create",
        help="Create an API token and print its secret once.",
    )
    token_create.add_argument("project_id", help="Project identifier.")
    token_create.add_argument(
        "--name",
        required=True,
        help="What holds this token, e.g. `pagerduty` or `ci`. Recorded on every task it files.",
    )
    token_create.add_argument(
        "--scope",
        action="append",
        choices=sorted(API_TOKEN_SCOPES),
        help="Scope to grant; repeatable. Defaults to `intake`.",
    )
    token_create.add_argument(
        "--responsible",
        metavar="LOGIN",
        help="The person the work it files is the responsibility of. "
        "Without one it is the project's owners'.",
    )
    add_db_option(
        token_create,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    set_handler(token_create, handle_token_create, "token create")

    token_list = token_commands.add_parser(
        "list",
        help="List a project's API tokens (secrets are never shown).",
    )
    token_list.add_argument("project_id", help="Project identifier.")
    add_db_option(
        token_list,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    add_json_option(token_list)
    set_handler(token_list, handle_token_list, "token list")

    token_revoke = token_commands.add_parser(
        "revoke",
        help="Revoke an API token so it can no longer authenticate.",
    )
    token_revoke.add_argument("project_id", help="Project identifier.")
    token_revoke.add_argument("token_id", help="API token identifier.")
    add_db_option(
        token_revoke,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    set_handler(token_revoke, handle_token_revoke, "token revoke")

