"""The model gateway (ADR-0047 section 7): `foreman gateway`.

These run on the server's own machine. ``set-key`` and ``remove-key`` change
``gateway.toml`` in Foreman's configuration directory; the server reads it at
each request, so nothing is restarted.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from functools import partial

from ..domain.gateway import (
    PROVIDERS,
    GatewayError,
    gateway_config_path,
    remove_provider_key,
    set_provider_key,
)
from ..services.gateway import gateway_status, gateway_usage
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    print_json,
    print_lines,
    read_or_print,
    set_handler,
)


def _counts(row: dict) -> str:
    return (
        f"{row['requests']} requests | input {row['input_tokens']} | output {row['output_tokens']} | "
        f"cache written {row['cache_creation_input_tokens']} | cache read {row['cache_read_input_tokens']}"
    )


def handle_gateway_status(args: argparse.Namespace) -> int:
    status = read_or_print(args, gateway_status, api_read=lambda api: api.get("/gateway"))
    if status is None:
        return 1
    if getattr(args, "as_json", False):
        print_json(status)
        return 0
    lines = ["Model gateway"]
    for provider in status["providers"]:
        if provider["configured"]:
            where = "the server's environment" if provider["key_from"] == "environment" else str(gateway_config_path())
            lines.append(f"- {provider['provider']}: key held (from {where}) | sends to {provider['base_url']}")
        else:
            lines.append(
                f"- {provider['provider']}: no key. A worker's step uses the worker machine's own "
                f"sign-in. Set one: `foreman gateway set-key {provider['provider']}`"
            )
    lines.append(f"Counted so far: {_counts(status['totals'])}")
    print_lines(*lines)
    return 0


def handle_gateway_usage(args: argparse.Namespace) -> int:
    usage = read_or_print(
        args,
        partial(gateway_usage, project_id=args.project_id),
        api_read=lambda api: api.get("/gateway-usage", {"project_id": args.project_id}),
    )
    if usage is None:
        return 1
    if getattr(args, "as_json", False):
        print_json(usage)
        return 0
    if not usage["usage"]:
        print_lines("The gateway has counted nothing" + (f" for {args.project_id}." if args.project_id else "."))
        return 0
    print_lines(
        "Tokens counted by the gateway",
        *(
            f"- {row['task_key'] or row['task_id'] or 'sprint ' + str(row['sprint_id'])} {row['title']} | {row['model'] or row['provider']} | "
            f"{row['steps']} step{'' if row['steps'] == 1 else 's'} | {_counts(row)}"
            for row in usage["usage"]
        ),
        f"Total: {_counts(usage['totals'])}",
    )
    return 0


def _read_key() -> str:
    """The key, from standard input: typed unseen, or piped. Never an argument."""

    if sys.stdin.isatty():
        return getpass.getpass("Key (not shown): ")
    return sys.stdin.readline()


def handle_gateway_set_key(args: argparse.Namespace) -> int:
    provider = PROVIDERS[args.provider]
    try:
        path = set_provider_key(provider, _read_key(), base_url=args.url)
    except GatewayError as exc:
        print(f"foreman: {exc}", file=sys.stderr)
        return 1
    print_lines(
        "Key kept",
        f"Provider: {provider.name}",
        f"Kept in: {path} (readable by this user alone)",
        "The server uses it from the next request. A worker's step now reaches "
        f"{provider.name} through the server.",
    )
    return 0


def handle_gateway_remove_key(args: argparse.Namespace) -> int:
    provider = PROVIDERS[args.provider]
    try:
        removed = remove_provider_key(provider)
    except GatewayError as exc:
        print(f"foreman: {exc}", file=sys.stderr)
        return 1
    print_lines(
        f"The key for {provider.name} was removed from {gateway_config_path()}."
        if removed
        else f"{gateway_config_path()} held no key for {provider.name}.",
        f"If the server's environment sets {provider.key_env}, that one is still used.",
    )
    return 0


def register_gateway(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman gateway` to the parser."""

    parser = subparsers.add_parser(
        "gateway",
        help="The model gateway: the server holds the model keys, and a worker's agents go through it.",
    )
    commands = parser.add_subparsers(dest="gateway_command")
    parser.set_defaults(handler=None, command_path="gateway")
    server_db = f"The server's database. {DB_OPTION_NOTE}"
    providers = sorted(PROVIDERS)

    status = commands.add_parser("status", help="Which providers the server holds a key for.")
    add_json_option(status)
    add_db_option(status, help_text=server_db)
    set_handler(status, handle_gateway_status, "gateway status")

    usage = commands.add_parser("usage", help="The tokens the gateway counted, by task (or sprint) and model.")
    usage.add_argument("project_id", nargs="?", help="One project; every project without it.")
    add_json_option(usage)
    add_db_option(usage, help_text=server_db)
    set_handler(usage, handle_gateway_usage, "gateway usage")

    set_key = commands.add_parser(
        "set-key",
        help="Keep a provider's API key on the server. The key is read from standard input.",
    )
    set_key.add_argument("provider", choices=providers)
    set_key.add_argument(
        "--url", help="Another address for the provider's API (a company's own proxy)."
    )
    set_handler(set_key, handle_gateway_set_key, "gateway set-key")

    remove = commands.add_parser("remove-key", help="Forget a provider's key.")
    remove.add_argument("provider", choices=providers)
    set_handler(remove, handle_gateway_remove_key, "gateway remove-key")

