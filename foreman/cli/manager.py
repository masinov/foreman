"""``foreman manager``: put the manager in charge of a project, show that, change it, end it (ADR manager-in-charge).

And ``foreman manager shell``, which starts a terminal marked as the project's
manager session: a Claude session in it reads and proposes, and what it
proposes is judged and recorded as the dashboard's manager's is.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any

from ..domain.mandates import UNTIL_FINISHED
from ..domain.on_a_copy import refuse_on_a_copy
from ..manager.proposals import MANAGER_SESSION_ENV, manager_turn
from ..services import Services
from ..services.mandates import DECISIONS_SHOWN, read_mandate
from ..store import ForemanStore
from .acting import acting_person
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    print_json,
    print_lines,
    read_or_print,
    resolve_db_path_or_print,
    resolve_project_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client


def _path(project_id: str) -> str:
    return f"/projects/{quote_segment(project_id)}/mandate"


def _shown(payload: dict[str, Any], *, as_json: bool, first: str | None = None) -> int:
    if as_json:
        print_json(payload)
    else:
        print_lines(*([first] if first else []), *_lines(payload))
    return 0


def _lines(payload: dict[str, Any]) -> list[str]:
    """A mandate as a person reads it: what it allows, today's spending, and what the manager decided."""

    project, mandate = payload["project_id"], payload["mandate"]
    if mandate is None:
        return [
            f"The manager is not in charge of {project}: it proposes, and a person confirms.",
            f"Put it in charge: `foreman manager charge {project} --goal ... --sprint ... --until ... --daily-limit ...`",
        ]
    lines = [
        f"The manager is {'in charge' if payload['in_charge'] else 'no longer in charge'} of {project}.",
        f"Goal: {mandate['goal']}",
        "Sprints: " + ", ".join(f"{item['title'] or item['id']} ({item['status']})" for item in mandate["sprints"]),
        "Until: " + (mandate["until"] or "the work of those sprints is finished"),
        f"Daily limit: ${mandate['daily_limit_usd']:.2f}",
        f"Given by: {mandate['given_by']} at {mandate['given_at']}",
    ]
    if mandate["changed_by"]:
        lines.append(f"Changed by: {mandate['changed_by']} at {mandate['changed_at']}")
    if not payload["in_charge"]:
        when = f" at {mandate['ended_at']}" if mandate["ended_at"] else ""
        lines.append(f"Ended by: {mandate['ended_by'] or 'foreman'}{when}. {mandate['ended_why']}")
    spending = payload["spending"]
    if spending:
        lines.append(
            f"Spent today: ${spending['spent_usd']:.2f} (runs ${spending['runs_usd']:.2f}, "
            f"the manager ${spending['manager_usd']:.2f})"
        )
        if spending["message"]:
            lines.append(spending["message"])
    total = payload["decisions_total"]
    if not total:
        return [*lines, "Decided: nothing yet."]
    shown = len(payload["decisions"])
    lines.append(f"Decided: {total}" + (f", the last {shown}:" if shown < total else ":"))
    for item in payload["decisions"]:
        lines.append(f"- {item['at']} | {item['what']} ({item['proposal_id']})")
        lines.append(f"    Why: {item['why']}")
    return lines


def handle_manager_show(args: argparse.Namespace) -> int:
    """Handle ``foreman manager show``."""

    if manager_turn() is not None:
        # The manager's own login may not read the people: they stay as their ids.
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            project = resolve_project_or_print(store, args.project_id)
            if project is None:
                return 1
            payload = read_mandate(
                store, project, now=datetime.now(timezone.utc), limit=args.limit, reads_people=False
            )
        return _shown(payload, as_json=args.as_json)
    found = read_or_print(
        args,
        lambda store: Services(store).mandates.read(args.project_id, limit=args.limit),
        api_read=lambda api: api.get(_path(args.project_id), {"limit": args.limit}),
    )
    return 1 if found is None else _shown(found, as_json=args.as_json)


def _changing(args: argparse.Namespace, by_api: Any, by_store: Any, done: str) -> int:
    """Make one change, by the server's API when signed in to one, else on the database as the signed-in person."""

    client = resolve_api_client(args)
    if client is not None:
        payload = api_call_or_print(lambda: by_api(client))
        return 1 if payload is None else _shown(payload, as_json=args.as_json, first=done)

    def change(store: ForemanStore) -> dict[str, Any]:
        return by_store(Services(store, person=acting_person(store)).mandates)

    payload = read_or_print(args, change)
    return 1 if payload is None else _shown(payload, as_json=args.as_json, first=done)


def handle_manager_charge(args: argparse.Namespace) -> int:
    """Handle ``foreman manager charge``."""

    wanted = {
        "goal": args.goal,
        "sprint_ids": args.sprint,
        "until": args.until,
        "daily_limit_usd": args.daily_limit,
    }
    return _changing(
        args,
        lambda client: client.post(_path(args.project_id), wanted),
        lambda mandates: mandates.give(args.project_id, **wanted),
        f"Done. End it at any moment with `foreman manager end {args.project_id}`.",
    )


def handle_manager_change(args: argparse.Namespace) -> int:
    """Handle ``foreman manager change``."""

    wanted = {
        "goal": args.goal,
        "sprint_ids": args.sprint,
        "until": args.until,
        "daily_limit_usd": args.daily_limit,
    }
    changes = {name: value for name, value in wanted.items() if value is not None}
    return _changing(
        args,
        lambda client: client.patch(_path(args.project_id), changes),
        lambda mandates: mandates.change(args.project_id, changes),
        "Changed.",
    )


def handle_manager_end(args: argparse.Namespace) -> int:
    """Handle ``foreman manager end``."""

    return _changing(
        args,
        lambda client: client.post(f"{_path(args.project_id)}/end", {"reason": args.reason}),
        lambda mandates: mandates.end(args.project_id, reason=args.reason),
        "Ended. From now on every proposal of the manager waits for a person.",
    )


def handle_manager_shell(args: argparse.Namespace) -> int:
    """Handle ``foreman manager shell``: a terminal marked as the project's manager session."""

    found = read_or_print(
        args,
        lambda store: {"id": Services(store).mandates.read(args.project_id, limit=1)["project_id"]},
        api_read=lambda api: {"id": api.get(_path(args.project_id))["project_id"]},
    )
    if found is None:
        return 1
    if args.print_only:
        print_lines(f"export {MANAGER_SESSION_ENV}={shlex.quote(found['id'])}")
        return 0
    refuse_on_a_copy()
    shell = os.environ.get("SHELL") or "/bin/sh"
    print(
        f"This shell is the manager session of {found['id']}: foreman reads and proposes in it, and "
        "changes nothing else. Start `claude` here; `exit` leaves it.",
        file=sys.stderr,
    )
    return subprocess.call([shell], env={**os.environ, MANAGER_SESSION_ENV: found["id"]})  # noqa: S603


def _add_terms(parser: argparse.ArgumentParser, *, required: bool) -> None:
    parser.add_argument("--goal", required=required, help="What it is to reach, in your words.")
    parser.add_argument(
        "--sprint",
        action="append",
        required=required,
        metavar="SPRINT_ID",
        help="A sprint it is in charge of. Give it once for each"
        + ("." if required else ": the ones you name replace the ones it has."),
    )
    parser.add_argument(
        "--until",
        required=required,
        metavar="TIME",
        help="When it ends: a time on the server's clock (2027-01-31T18:00), or "
        f"`{UNTIL_FINISHED}`, when the work of those sprints is finished.",
    )
    parser.add_argument(
        "--daily-limit",
        type=float,
        required=required,
        metavar="DOLLARS",
        help="What the project may spend in a day. At the limit no new step starts until the next day.",
    )


def register_manager(subparsers: argparse._SubParsersAction) -> None:
    """Register ``foreman manager``."""

    manager = subparsers.add_parser(
        "manager",
        help="Put the manager in charge of a project, show what it decided, change or end it",
        description="Until a person puts it in charge, the manager proposes and a person confirms. "
        "See docs/guide/the-manager-in-charge.md.",
    )
    commands = manager.add_subparsers(dest="manager_command", metavar="command", required=True)

    def command(name: str, handler: Any, help_text: str) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text, description=help_text)
        parser.add_argument("project_id", help="The project.")
        add_db_option(parser, help_text=f"The database. {DB_OPTION_NOTE}")
        set_handler(parser, handler, f"manager {name}")
        return parser

    charge = command(
        "charge", handle_manager_charge, "Put the manager in charge: an owner of the project or an administrator."
    )
    _add_terms(charge, required=True)
    add_json_option(charge)

    show = command("show", handle_manager_show, "Who put it in charge, of what, until when, and what it decided.")
    show.add_argument("--limit", type=int, default=DECISIONS_SHOWN, help="How many of its decisions to show.")
    add_json_option(show)

    change = command("change", handle_manager_change, "Change the goal, the sprints, the end or the day's limit.")
    _add_terms(change, required=False)
    add_json_option(change)

    end = command("end", handle_manager_end, "End it now: from then on every proposal waits for a person.")
    end.add_argument("--reason", help="Why, for the record.")
    add_json_option(end)

    shell = command(
        "shell", handle_manager_shell, "Start a shell that is the project's manager session, to run `claude` in."
    )
    shell.add_argument(
        "--print", dest="print_only", action="store_true", help="Print the line that marks a shell instead."
    )
