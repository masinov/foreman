"""The per-task git worktrees Foreman owns."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..services import Services
from ..services.errors import InvalidRequestError
from ..store import ForemanStore, redacted_address
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client


def handle_worktree_list(args: argparse.Namespace) -> int:
    """Handle ``foreman worktree list``."""

    client = resolve_api_client(args)
    if client is not None:
        listing = api_call_or_print(
            lambda: client.get(f"/projects/{quote_segment(args.project_id)}/worktrees")
        )
        if listing is None:
            return 1
        if args.as_json:
            print_json(listing)
            return 0
        lines = [
            "Worktrees",
            f"Server: {client.server}",
            f"Project: {args.project_id}",
            f"Root: {listing['root']}",
        ]
        if not listing["worktrees"]:
            lines.append("- none")
        for entry in listing["worktrees"]:
            parts = [entry["slug"], f"branch={entry['branch'] or 'detached'}"]
            if entry["is_integration"]:
                parts.append("role=integration")
            if entry["task_key"] is not None:
                parts.append(f"task={entry['task_key']}")
                parts.append(f"status={entry['task_status']}")
            if not entry["exists"]:
                parts.append("missing=true")
            lines.append(f"- {' | '.join(parts)}")
            lines.append(f"  {entry['path']}")
        print_lines(*lines)
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        db_path = store.db_path
        try:
            listing = Services(store).worktrees.list_worktrees(project.id)
        except InvalidRequestError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.as_json:
        print_json(listing)
        return 0

    lines = [
        "Worktrees",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {project.id} | {project.name}",
        f"Root: {listing['root']}",
    ]
    if not listing["worktrees"]:
        lines.append("- none")
    for entry in listing["worktrees"]:
        parts = [entry["slug"], f"branch={entry['branch'] or 'detached'}"]
        if entry["is_integration"]:
            parts.append("role=integration")
        if entry["task_key"] is not None:
            parts.append(f"task={entry['task_key']}")
            parts.append(f"status={entry['task_status']}")
        if not entry["exists"]:
            parts.append("missing=true")
        lines.append(f"- {' | '.join(parts)}")
        lines.append(f"  {entry['path']}")
    print_lines(*lines)
    return 0


def _pruned_lines(result: dict[str, Any]) -> list[str]:
    """What a prune removed and kept, and what a kept tree holds that is on no branch."""

    removed = result.get("removed") or []
    kept = result.get("kept") or []
    lines = [f"Removed: {len(removed)}"]
    lines += [f"- {entry['slug']} | {entry['path']}" for entry in removed]
    lines.append(f"Kept: {len(kept)}")
    for entry in kept:
        lines.append(f"- {entry['slug']} | {entry['path']}")
        # A server from before this was said answers without it.
        if entry.get("holds"):
            lines.append(f"  not removed: it holds {entry['holds']}")
    return lines


def handle_worktree_prune(args: argparse.Namespace) -> int:
    """Handle ``foreman worktree prune``."""

    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(f"/projects/{quote_segment(args.project_id)}/worktrees/prune", {})
        )
        if result is None:
            return 1
        lines = [
            "Pruned worktrees",
            f"Server: {client.server}",
            f"Project: {args.project_id}",
            f"Root: {result.get('root', '')}",
            *_pruned_lines(result),
        ]
        print_lines(*lines)
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        db_path = store.db_path
        try:
            result = Services(store).worktrees.prune_worktrees(project.id)
        except InvalidRequestError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    lines = [
        "Pruned worktrees",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {project.id} | {project.name}",
        f"Root: {result['root']}",
        *_pruned_lines(result),
    ]
    print_lines(*lines)
    return 0


def register_worktree(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman worktree` to the parser."""

    worktree_parser = subparsers.add_parser(
        "worktree",
        help="Inspect and clean up the per-task git worktrees Foreman owns.",
    )
    worktree_commands = worktree_parser.add_subparsers(dest="worktree_command")
    worktree_parser.set_defaults(handler=None, command_path="worktree")

    worktree_list = worktree_commands.add_parser(
        "list",
        help="List the worktrees Foreman owns for a project.",
    )
    worktree_list.add_argument("project_id", help="Project identifier.")
    add_db_option(
        worktree_list,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    add_json_option(worktree_list)
    set_handler(worktree_list, handle_worktree_list, "worktree list")

    worktree_prune = worktree_commands.add_parser(
        "prune",
        help="Remove worktrees of done or cancelled tasks and dangling entries.",
    )
    worktree_prune.add_argument("project_id", help="Project identifier.")
    add_db_option(
        worktree_prune,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    set_handler(worktree_prune, handle_worktree_prune, "worktree prune")

