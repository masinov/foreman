"""``foreman ci``: what CI says of the default branch, and putting a failure aside (ADR ci-on-the-default-branch)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from typing import Any

from ..domain.ci import FAILED, CiJob, names_of
from ..mutations import MutationError
from ..mutations.authority import NotAllowed
from ..services.actors import show_actors
from ..services.ci import COMMITS_SHOWN, read_ci
from ..store import ForemanStore
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    cli_mutations,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client


def handle_ci_show(args: argparse.Namespace) -> int:
    """Handle ``foreman ci show``."""

    client = resolve_api_client(args)
    if client is not None:
        payload = api_call_or_print(
            lambda: client.get(f"/projects/{quote_segment(args.project_id)}/ci", {"limit": max(1, args.limit)})
        )
        return 1 if payload is None else _show(payload, args.as_json)

    def show(store: ForemanStore, project: Any) -> int:
        return _show(show_actors(store, read_ci(store, project, limit=max(1, args.limit))), args.as_json)

    return _with_project(args, show)


def handle_ci_aside(args: argparse.Namespace) -> int:
    """Handle ``foreman ci aside``."""

    client = resolve_api_client(args)
    if client is not None:
        payload = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(args.project_id)}/ci/aside", {"commit": args.commit, "reason": args.reason}
            )
        )
        return 1 if payload is None else _show(payload, args.as_json, first="Put aside.")

    def aside(store: ForemanStore, project: Any) -> int:
        try:
            cli_mutations(store).put_ci_aside(project, commit=args.commit, reason=args.reason)
        except (MutationError, NotAllowed) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return _show(show_actors(store, read_ci(store, project)), args.as_json, first="Put aside.")

    return _with_project(args, aside)


def _with_project(args: argparse.Namespace, run: Callable[[ForemanStore, Any], int]) -> int:
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        return 1 if project is None else run(store, project)


def ci_lines(status: dict[str, Any]) -> list[str]:
    """The lines ``foreman config`` and ``foreman ci show`` say it in: what CI says, and where it is read."""

    lines = [f"CI: {status['words']}"]
    if status["reads"]:
        with_what = f"with the token in {status['token_env']}" if status["token_env"] else "without a token"
        lines.append(f"CI is read at {status['source']}, {with_what}; last read: {status['read_at'] or 'never'}")
    return lines


def _show(payload: dict[str, Any], as_json: bool, *, first: str | None = None) -> int:
    if as_json:
        print_json(payload)
        return 0
    lines = [*([first] if first else []), *ci_lines(payload)]
    waiting = payload["waiting"]
    if waiting:
        lines.append(f"Waiting for a person: {len(waiting)}. Put aside: `foreman ci aside {payload['project_id']}`")
    if payload["commits"]:
        lines.append("Commits, the last one first:")
        for item in payload["commits"]:
            lines.extend(_commit_lines(item))
    print_lines(*lines)
    return 0


def _commit_lines(item: dict[str, Any]) -> list[str]:
    jobs = [CiJob(job["name"], job["url"]) for job in item["jobs"]]
    parts = [item["commit"][:12], item["seen_at"], "no result" if item["state"] == "none" else item["state"]]
    if item["state"] == FAILED and jobs:
        parts.append(names_of(jobs, shown=len(jobs)))
    if item["detail"]:
        parts.append(item["detail"])
    if item["tasks"]:
        parts.append("merged with " + ", ".join(task["task_key"] or task["id"] for task in item["tasks"]))
    if item["green_at"]:
        parts.append(f"passed again at {item['green_commit'][:12]}, {item['green_at']}")
    elif item["aside_at"]:
        why = f": {item['aside_reason']}" if item["aside_reason"] else ""
        parts.append(f"put aside by {item['aside_by']}{why}")
    return [f"- {' | '.join(parts)}", *(f"    {job.url}" for job in jobs if item["state"] == FAILED)]


def register_ci(subparsers: argparse._SubParsersAction) -> None:
    """Register ``foreman ci``."""

    ci = subparsers.add_parser(
        "ci",
        help="What CI says of a project's default branch, and putting a failure aside",
        description="Foreman reads what CI said of the default branch's commits from the repository's forge. "
        "See docs/guide/ci-on-the-default-branch.md.",
    )
    commands = ci.add_subparsers(dest="ci_command", metavar="command", required=True)

    def command(name: str, handler: Any, help_text: str) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text, description=help_text)
        parser.add_argument("project_id", help="The project.")
        add_db_option(parser, help_text=f"The database. {DB_OPTION_NOTE}")
        add_json_option(parser)
        set_handler(parser, handler, f"ci {name}")
        return parser

    show = command("show", handle_ci_show, "Whether CI passes, what fails, and the last commits. Asks no forge.")
    show.add_argument("--limit", type=int, default=COMMITS_SHOWN, help="How many commits to show.")
    aside = command("aside", handle_ci_aside, "Put the failures that wait for a person aside; they stay on record.")
    aside.add_argument("--commit", help="The last failed commit you saw, in full: one that came after it still waits.")
    aside.add_argument("--reason", help="Why, for the record.")
