"""``foreman resource``: the registry of resources (ADR-0051 decision 9).

A resource lives at the server (the default), at a project (``--project``)
or at a worker's machine (``--worker``). The server's and a worker's are
host-level (ADR-0017): these commands are their only way in. The reads take
``--json`` and print what the API returns (``foreman.services.resources``).
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..domain.errors import ForemanError
from ..domain.resources import BACKEND_WORDS, backend_steps_name, backend_steps_words
from ..mutations import resources as resource_changes
from ..services.resources import list_resources, resource_origin, show_resource
from ..store import ForemanStore
from .acting import acting_name, acting_person
from .resource_hold import add_hold_parser
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    indented,
    print_json,
    print_lines,
    read_or_print,
    resolve_db_path_or_print,
    set_handler,
)
from .remote import quote_segment


def _where(resource: dict[str, Any]) -> str:
    if resource["place"] == "project":
        return f"project {resource['project_id']}"
    if resource["place"] == "worker":
        return f"worker {resource['worker_name'] or resource['worker_id']}"
    return "the server"


def _held_words(resource: dict[str, Any]) -> str:
    held = resource["held_by"]
    if not held:
        return "held by none"
    names = ", ".join(
        "another project"
        if holder["another_project"]
        else (
            f"{holder['task_key']} (engine {holder['holder_id']})"
            if holder.get("task_key")
            else (
                f"sprint {holder['sprint_id']} (engine {holder['holder_id']})"
                if holder.get("sprint_id")
                else holder["holder_id"]
            )
        )
        for holder in held
    )
    return f"held by {len(held)}: {names}"


def _decided_words(resource: dict[str, Any]) -> str:
    if resource["decided_by"] == "foreman":
        number = resource["holders"]
        return f"Foreman counts it: {number} holder{'s' if number != 1 else ''} at once, {_held_words(resource)}"
    if resource["decided_by"] == "manager":
        return f"decided by a manager outside: {resource['manager']}"
    return "recorded only"


def _line(resource: dict[str, Any]) -> str:
    """A resource on one line, and the further lines of how to remove it below."""

    parts = [resource["name"], _where(resource), _decided_words(resource)]
    if resource.get("waits_confirmation"):
        parts.append("reported by an agent, not yet confirmed")
    if "used_by_projects" in resource:
        parts.append(f"used by: {', '.join(resource['used_by_projects']) or 'no project'}")
    if resource.get("caps_backend"):
        parts.append(f"taken by every {resource['caps_backend']} step (max_parallel_steps)")
    if resource["description"]:
        parts.append(resource["description"])
    # A server from before these were recorded answers without them.
    if "made_by" in resource:
        parts.append(f"made by: {resource['made_by']['words']}")
        parts.append(f"to remove it: {indented(resource['remove_how_words'], 4)}")
    return "- " + " | ".join(parts)


def _origin_lines(resource: dict[str, Any]) -> list[str]:
    """Who made a resource and how to remove it; a command of several lines keeps them."""

    if "made_by" not in resource:
        return []
    return [
        f"Made by: {resource['made_by']['words']}",
        f"How to remove it: {indented(resource['remove_how_words'])}",
    ]


def _waiting_lines(resources: list[dict[str, Any]]) -> list[str]:
    """What agents reported and no owner has confirmed, and what an owner does about it."""

    waiting = [item for item in resources if item.get("waits_confirmation")]
    if not waiting:
        return []
    return [
        "",
        f"Waiting for an owner to confirm: {len(waiting)}",
        *(f"- foreman resource confirm {item['name']} --project {item['project_id']}" for item in waiting),
        "(`resource change` corrects one, which confirms it; `resource remove` takes the record away.)",
    ]


def handle_resource_add(args: argparse.Namespace) -> int:
    return _change(
        args,
        lambda store: resource_changes.add_resource(
            store,
            args.name,
            project_id=args.project,
            worker_name=args.worker,
            holders=args.holders,
            manager=args.manager,
            description=args.description,
            location=args.where,
            secret_ref=args.secret_ref,
            made_by_task=args.made_by_task,
            remove_how=args.remove_how,
            person=acting_person(store),
            host_level=True,
            actor=acting_name(store),
        ),
        "Resource added",
    )


def handle_resource_change(args: argparse.Namespace) -> int:
    return _change(
        args,
        lambda store: resource_changes.change_resource(
            store,
            args.name,
            project_id=args.project,
            worker_name=args.worker,
            made_by_task=args.made_by_task,
            made_by_actor=args.made_by_me,
            remove_how=args.remove_how,
            location=args.where,
            secret_ref=args.secret_ref,
            person=acting_person(store),
            host_level=True,
            actor=acting_name(store),
        ),
        "Resource changed",
    )


def handle_resource_confirm(args: argparse.Namespace) -> int:
    return _change(
        args,
        lambda store: resource_changes.confirm_resource(
            store,
            args.name,
            project_id=args.project,
            person=acting_person(store),
            actor=acting_name(store),
        ),
        "Resource confirmed",
    )


def handle_resource_remove(args: argparse.Namespace) -> int:
    return _change(
        args,
        lambda store: resource_changes.remove_resource(
            store,
            args.name,
            project_id=args.project,
            worker_name=args.worker,
            person=acting_person(store),
            host_level=True,
        ),
        "Resource removed",
    )


def _change(args: argparse.Namespace, change: Any, title: str) -> int:
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            resource = change(store)
            shown = _origin_lines(resource_origin(store, resource)) if title != "Resource removed" else []
        except ForemanError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    where = (
        f"project {resource.project_id}"
        if resource.place == "project"
        else f"worker {args.worker}" if resource.place == "worker" else "the server"
    )
    lines = [title, f"Resource: {resource.name}", f"Where it lives: {where}"]
    if title == "Resource added":
        if resource.decided_by == "foreman":
            lines.append(f"Who decides its use: Foreman, {resource.holders} holder(s) at once")
        elif resource.decided_by == "manager":
            lines.append(f"Who decides its use: a manager outside, {resource.manager}")
        else:
            lines.append("Who decides its use: nobody, it is recorded only")
        if resource.place == "server":
            lines.append(
                f"A project uses it once it names it: `foreman resource use {resource.name} --project <project>`."
            )
    print_lines(*lines, *shown)
    return 0


def handle_resource_use(args: argparse.Namespace) -> int:
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            resource, changed = resource_changes.use_server_resource(
                store,
                args.name,
                args.project,
                use=not args.off,
                person=acting_person(store),
                actor=acting_name(store),
            )
        except ForemanError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.off:
        said = "no longer uses" if changed else "did not use"
    else:
        said = "now uses" if changed else "already used"
    print_lines(f"Project {args.project} {said} the server's resource {resource.name}.")
    return 0


def handle_resource_max_parallel_steps(args: argparse.Namespace) -> int:
    """Show or set how many of a backend's steps run at once on this server."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            backend = resource_changes.clean_backend(args.backend)
            if args.number is None:
                number = resource_changes.max_parallel_steps(store, backend)
            else:
                resource = resource_changes.set_max_parallel_steps(
                    store,
                    backend,
                    args.number,
                    person=acting_person(store),
                    host_level=True,
                    actor=acting_name(store),
                )
                number = resource.holders if resource is not None else None
        except ForemanError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    words = backend_steps_words(backend, number)
    if number is None:
        print_lines(f"max_parallel_steps for {backend}: unlimited ({words}).")
    else:
        print_lines(
            f"max_parallel_steps for {backend}: {number} ({words}).",
            f"Every {BACKEND_WORDS[backend]} step of every project takes the server's resource "
            f"{backend_steps_name(backend)}; a step over the cap waits at its step, keeping its place.",
        )
    return 0


def handle_resource_list(args: argparse.Namespace) -> int:
    if args.project and args.worker:
        print("Name a project or a worker, not both.", file=sys.stderr)
        return 1
    def api_list(api):
        if args.project:
            return api.get(f"/projects/{quote_segment(args.project)}/resources")
        params: dict[str, Any] = {}
        if args.worker:
            params["worker"] = args.worker
        if args.server:
            params["server_only"] = True
        return api.get("/resources", params)

    listing = read_or_print(
        args,
        lambda store: list_resources(
            store, project_id=args.project, worker_name=args.worker, server_only=args.server
        ),
        api_read=api_list,
    )
    if listing is None:
        return 1
    if args.as_json:
        print_json(listing)
        return 0
    lines: list[str] = []
    if args.project:
        lines += [f"Resources of project {args.project}"]
        lines += [_line(item) for item in listing["resources"]] or ["- none of its own"]
        lines += ["", "The server's resources it uses"]
        lines += [_line(item) for item in listing["uses"]] or ["- none"]
        # A server from before these were listed answers without them.
        for title, key in (
            ("Resources of the workers that may serve it", "of_workers"),
            ("Caps on a backend's steps, for every project", "caps"),
        ):
            if listing.get(key):
                lines += ["", title, *(_line(item) for item in listing[key])]
    elif not listing["resources"]:
        lines = [
            "Resources: none.",
            "Add one: `foreman resource add <name> [--project P | --worker W] [--holders N]`",
        ]
    else:
        lines = ["Resources", *(_line(item) for item in listing["resources"])]
    lines += _waiting_lines(listing["resources"])
    print_lines(*lines)
    return 0


def handle_resource_show(args: argparse.Namespace) -> int:
    if args.project and args.worker:
        print("Name a project or a worker, not both.", file=sys.stderr)
        return 1
    def api_show(api):
        name = quote_segment(args.name)
        if args.project:
            return api.get(f"/projects/{quote_segment(args.project)}/resources/{name}")
        return api.get(f"/resources/{name}", {"worker": args.worker})

    shown = read_or_print(
        args,
        lambda store: show_resource(
            store, args.name, project_id=args.project, worker_name=args.worker
        ),
        api_read=api_show,
    )
    if shown is None:
        return 1
    if args.as_json:
        print_json(shown)
        return 0
    resource = shown["resource"]
    lines = [
        f"Resource: {resource['name']}",
        f"Where it lives: {_where(resource)}",
        f"Who decides its use: {_decided_words(resource)}",
    ]
    for holder in resource["held_by"]:
        who = (
            "another project's step"
            if holder["another_project"]
            else (
                f"sprint {holder['sprint_id']} ({holder['holder_id']})"
                if holder.get("sprint_id")
                else holder["holder_id"]
            )
        )
        lines.append(f"  - {who}, since {holder['acquired_at']}, until {holder['expires_at']}")
    if resource["description"]:
        lines.append(f"Description: {resource['description']}")
    if resource["location"]:
        lines.append(f"Where it is: {resource['location']}")
    if resource["secret_ref"]:
        lines.append(f"Its secret is kept at: {resource['secret_ref']}")
    if "used_by_projects" in resource:
        lines.append(f"Used by: {', '.join(resource['used_by_projects']) or 'no project'}")
    lines += _origin_lines(resource)
    lines.append(f"Added by {resource['created_by'] or 'the server'} at {resource['created_at']}")
    if resource.get("waits_confirmation"):
        lines += [f"Reported by {resource['reported_by']}, not yet confirmed", *_waiting_lines([resource])[2:]]
    elif resource.get("reported_by"):
        lines.append(
            f"Reported by {resource['reported_by']}, confirmed by {resource['confirmed_by'] or 'the server'} "
            f"at {resource['confirmed_at']}"
        )
    if resource.get("changed_at"):
        lines.append(f"Last changed by {resource['changed_by'] or 'the server'} at {resource['changed_at']}")
    print_lines(*lines)
    return 0


REMOVE_HOW_HELP = (
    "How to remove it, in plain words or as a command. Foreman shows it and never runs it; "
    "name a secret by where it is kept (`env:STAGING_TOKEN`), never its value."
)


def _add_place_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--project", help="A project's resource, by the project's id.")
    group.add_argument("--worker", help="A worker's resource, by the worker's name.")


def register_resource(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman resource` to the parser."""

    parser = subparsers.add_parser(
        "resource",
        help="The registry of resources that tasks share: at the server, a project or a worker.",
    )
    commands = parser.add_subparsers(dest="resource_command")
    parser.set_defaults(handler=None, command_path="resource")
    server_db = f"The server's database. {DB_OPTION_NOTE}"

    add = commands.add_parser(
        "add",
        help="Record a resource: the server's (host-level), a project's or a worker's.",
    )
    add.add_argument("name", help="Its name: lower-case letters, digits, `.`, `_` and `-`.")
    _add_place_options(add)
    decides = add.add_mutually_exclusive_group()
    decides.add_argument(
        "--holders",
        type=int,
        help="Foreman counts its use: how many may hold it at once (1 is exclusive).",
    )
    decides.add_argument(
        "--manager",
        help="A manager outside Foreman decides its use (a cluster's scheduler): its name.",
    )
    add.add_argument("--description", help="What it is.")
    add.add_argument("--where", help="Where it is: an address, a bucket's name, a machine's.")
    add.add_argument(
        "--secret-ref",
        help="Where its secret is kept, such as `env:STAGING_TOKEN`; never the secret itself.",
    )
    add.add_argument(
        "--made-by-task",
        metavar="KEY",
        help="The task that made it, by key or id. Without it: whoever records it made it.",
    )
    add.add_argument("--remove-how", metavar="TEXT", help=REMOVE_HOW_HELP)
    add_db_option(add, help_text=server_db)
    set_handler(add, handle_resource_add, "resource add")

    listing = commands.add_parser(
        "list",
        help="List resources with their number and holders: all, or a project's, a worker's or the server's.",
    )
    place = listing.add_mutually_exclusive_group()
    place.add_argument(
        "--project", help="A project's own resources and the server's it uses."
    )
    place.add_argument("--worker", help="A worker's resources, by the worker's name.")
    place.add_argument("--server", action="store_true", help="The server's resources only.")
    add_json_option(listing)
    add_db_option(listing, help_text=server_db)
    set_handler(listing, handle_resource_list, "resource list")

    show = commands.add_parser("show", help="Show one resource and who holds it.")
    show.add_argument("name", help="The resource's name.")
    _add_place_options(show)
    add_json_option(show)
    add_db_option(show, help_text=server_db)
    set_handler(show, handle_resource_show, "resource show")

    change = commands.add_parser(
        "change",
        help=(
            "Set or correct who made a resource, where it is, where its secret is kept and how to "
            "remove it. One an agent reported is confirmed by it."
        ),
    )
    change.add_argument("name", help="The resource's name.")
    _add_place_options(change)
    maker = change.add_mutually_exclusive_group()
    maker.add_argument("--made-by-task", metavar="KEY", help="The task that made it, by key or id.")
    maker.add_argument("--made-by-me", action="store_true", help="No task made it: you did.")
    change.add_argument(
        "--remove-how", metavar="TEXT", help=f"{REMOVE_HOW_HELP} An empty text takes away what is recorded."
    )
    change.add_argument("--where", help="Where it is: an address, a bucket's name, a machine's.")
    change.add_argument(
        "--secret-ref",
        help="Where its secret is kept, such as `env:STAGING_TOKEN`; never the secret itself.",
    )
    add_db_option(change, help_text=server_db)
    set_handler(change, handle_resource_change, "resource change")

    confirm = commands.add_parser(
        "confirm",
        help="Confirm a resource an agent reported it made, as recorded: steps may name it from then on.",
    )
    confirm.add_argument("name", help="The resource's name.")
    confirm.add_argument("--project", required=True, help="The project, by id.")
    add_db_option(confirm, help_text=server_db)
    set_handler(confirm, handle_resource_confirm, "resource confirm")

    remove = commands.add_parser(
        "remove", help="Remove a resource. A project cannot remove the server's."
    )
    remove.add_argument("name", help="The resource's name.")
    _add_place_options(remove)
    add_db_option(remove, help_text=server_db)
    set_handler(remove, handle_resource_remove, "resource remove")

    use = commands.add_parser(
        "use", help="Name a server's resource the project may use (--off: stop using it)."
    )
    use.add_argument("name", help="The server's resource, by name.")
    use.add_argument("--project", required=True, help="The project, by id.")
    use.add_argument("--off", action="store_true", help="The project stops using it.")
    add_db_option(use, help_text=server_db)
    set_handler(use, handle_resource_use, "resource use")

    steps = commands.add_parser(
        "max-parallel-steps",
        help=(
            "Show or set how many of a backend's steps run at once on this server "
            "(host-level; default unlimited)."
        ),
    )
    steps.add_argument("backend", help=f"The backend: {', '.join(sorted(BACKEND_WORDS))}.")
    steps.add_argument(
        "number",
        nargs="?",
        help="How many at once (1 or more), or `unlimited`. Without it: the cap in force.",
    )
    add_db_option(steps, help_text=server_db)
    set_handler(steps, handle_resource_max_parallel_steps, "resource max-parallel-steps")

    add_hold_parser(commands, set_handler)
