"""`foreman role` and `foreman workflow`: a project's own or the workspace's defaults (ADR-0024)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import tomlkit

from ..data import definition_text
from ..definitions.layers import (
    ROLE,
    WORKFLOW,
    DefinitionError,
    readable_definitions,
    remove_definition,
    save_role,
    save_workflow,
)
from ..definitions.roles import BACKENDS
from ..runner.model_check import check_model
from ..store import ForemanStore
from .acting import acting_name
from .common import add_json_option, print_json, print_lines, resolve_db_path_or_print, set_handler
from .remote import api_call_or_print, quote_segment, resolve_api_client

WORKSPACE_NAME = "the workspace"


def _scope(args: argparse.Namespace) -> str | None:
    """The project id the definitions module takes: None is the workspace."""

    return None if args.workspace else args.project_id


def _label(args: argparse.Namespace) -> str:
    return WORKSPACE_NAME if args.workspace else args.project_id


def _origin(definition_id: str, own: dict[str, str], shipped: frozenset[str], workspace: bool) -> str:
    if definition_id not in own:
        return "shipped"
    owner = "the workspace" if workspace else "this project"
    if definition_id in shipped:
        return f"changed for {owner}"
    return "the workspace's own" if workspace else "this project's own"


def _open(args: argparse.Namespace):
    if args.workspace == (args.project_id is not None):
        print("Name a project, or pass --workspace for the workspace's defaults, not both.", file=sys.stderr)
        return None
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return None
    store = ForemanStore(db_path)
    store.initialize()
    if not args.workspace and store.get_project(args.project_id) is None:
        print(f"Unknown project: {args.project_id}", file=sys.stderr)
        store.close()
        return None
    return store


def _broken_line(definition_id: str, reason: str) -> str:
    return f"{definition_id} | cannot be used: {reason}"


def _print_warnings(warnings) -> None:
    """What a workflow's author should know, apart from the output: it refuses nothing."""

    for warning in warnings or ():
        print(f"Warning: {warning}", file=sys.stderr)


def _parts(definitions, kind: str):
    if kind == ROLE:
        return definitions.roles, definitions.own_roles, definitions.shipped_roles
    return definitions.workflows, definitions.own_workflows, definitions.shipped_workflows


def _remote_definitions_path(args: argparse.Namespace) -> str:
    return "/definitions" if args.workspace else f"/projects/{quote_segment(args.project_id)}/definitions"


def _remote_item_path(args: argparse.Namespace, definition_id: str) -> str:
    kinds = "roles" if args.kind == ROLE else "workflows"
    did = quote_segment(definition_id)
    if args.workspace:
        return f"/{kinds}/{did}"
    return f"/projects/{quote_segment(args.project_id)}/{kinds}/{did}"


def handle_list(args: argparse.Namespace) -> int:
    if args.workspace == (args.project_id is not None):
        print("Name a project, or pass --workspace for the workspace's defaults, not both.", file=sys.stderr)
        return 1
    client = resolve_api_client(args)
    if client is not None:
        data = api_call_or_print(lambda: client.get(_remote_definitions_path(args)))
        if data is None:
            return 1
        items = data.get("roles" if args.kind == ROLE else "workflows") or []
        rows = []
        for item in items:
            row = {"id": item["id"], "name": item["name"], "origin": item.get("origin", "shipped")}
            if args.kind == ROLE:
                fields = item.get("fields") or {}
                row.update(
                    backend=fields.get("backend", ""),
                    model=fields.get("model", ""),
                    model_ladder=list(fields.get("model_ladder") or ()),
                )
            rows.append(row)
        broken = [item for item in data.get("broken") or [] if item["kind"] == args.kind]
        if args.as_json:
            print_json({"scope": _scope(args), "kind": args.kind, args.kind + "s": rows, "broken": broken})
            return 0
        lines = [f"{args.kind.capitalize()}s of {_label(args)}"]
        for row in rows:
            line = f"{row['id']} | {row['name']} | {row['origin']}"
            if args.kind == ROLE:
                model = " -> ".join(row["model_ladder"]) or row["model"] or "project default"
                line += f" | {row['backend']} | {model}"
            lines.append(line)
        lines.extend(_broken_line(item["id"], item["reason"]) for item in broken)
        print_lines(*lines)
        return 0

    store = _open(args)
    if store is None:
        return 1
    with store:
        definitions = readable_definitions(store, _scope(args))
        loaded, own, shipped = _parts(definitions, args.kind)
        broken = {
            found.definition_id: {"kind": found.kind, "id": found.definition_id, "reason": found.reason}
            for found in definitions.broken
            if found.kind == args.kind
        }
        rows = [
            {
                "id": definition_id,
                "name": definition.name,
                "origin": _origin(definition_id, own, shipped, args.workspace),
            }
            for definition_id, definition in loaded.items()
            if definition_id not in broken
        ]
        if args.kind == ROLE:
            for row in rows:
                agent = loaded[row["id"]].agent
                row.update(backend=agent.backend, model=agent.model, model_ladder=list(agent.model_ladder))
                if row["id"] not in own and row["id"] in definitions.default_roles:
                    row["origin"] = "workspace default"
        if args.as_json:
            print_json(
                {
                    "scope": _scope(args),
                    "kind": args.kind,
                    args.kind + "s": rows,
                    "broken": list(broken.values()),
                }
            )
            return 0
        lines = [f"{args.kind.capitalize()}s of {_label(args)}"]
        for row in rows:
            line = f"{row['id']} | {row['name']} | {row['origin']}"
            if args.kind == ROLE:
                model = " -> ".join(row["model_ladder"]) or row["model"] or "project default"
                line += f" | {row['backend']} | {model}"
            lines.append(line)
        lines.extend(_broken_line(item["id"], item["reason"]) for item in broken.values())
        print_lines(*lines)
    return 0


def handle_show(args: argparse.Namespace) -> int:
    if args.workspace == (args.project_id is not None):
        print("Name a project, or pass --workspace for the workspace's defaults, not both.", file=sys.stderr)
        return 1
    client = resolve_api_client(args)
    if client is not None:
        data = api_call_or_print(lambda: client.get(_remote_definitions_path(args)))
        if data is None:
            return 1
        items = [
            *(data.get("roles" if args.kind == ROLE else "workflows") or []),
            *(item for item in data.get("broken") or [] if item["kind"] == args.kind),
        ]
        match = next((item for item in items if item["id"] == args.definition_id), None)
        if match is None:
            print(f"Unknown {args.kind}: {args.definition_id}", file=sys.stderr)
            return 1
        text = str(match.get("text") or "")
        if args.as_json:
            print_json(
                {
                    "id": args.definition_id,
                    "kind": args.kind,
                    "origin": match.get("origin", "shipped"),
                    "text": text,
                }
            )
            return 0
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        if match.get("reason"):
            print(f"It cannot be used: {match['reason']}", file=sys.stderr)
        _print_warnings(match.get("warnings"))
        return 0

    store = _open(args)
    if store is None:
        return 1
    with store:
        definitions = readable_definitions(store, _scope(args))
        loaded, own, shipped = _parts(definitions, args.kind)
        broken = next(
            (
                found
                for found in definitions.broken
                if (found.kind, found.definition_id) == (args.kind, args.definition_id)
            ),
            None,
        )
        if args.definition_id not in loaded and broken is None:
            print(f"Unknown {args.kind}: {args.definition_id}", file=sys.stderr)
            return 1
        defaults = definitions.default_roles if args.kind == ROLE else definitions.default_workflows
        text = broken.text if broken else own.get(args.definition_id, defaults.get(args.definition_id))
        if text is None:
            text = definition_text(Path(loaded[args.definition_id].source_path))
        if args.as_json:
            print_json(
                {
                    "id": args.definition_id,
                    "kind": args.kind,
                    "origin": (
                        "workspace default" if args.definition_id not in own and args.definition_id in defaults
                        else _origin(args.definition_id, own, shipped, args.workspace)
                    ),
                    "text": text,
                }
            )
            return 0
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        if broken is not None:
            # Not in the text, which may be sent to a file to correct and set.
            print(f"It cannot be used: {broken.reason}", file=sys.stderr)
        elif args.kind == WORKFLOW:
            _print_warnings(loaded[args.definition_id].warnings())
    return 0


def handle_use(args: argparse.Namespace) -> int:
    from ..services.definition_forms import role_with_backend

    if args.workspace == (args.project_id is not None):
        print("Name a project, or pass --workspace for the workspace's defaults, not both.", file=sys.stderr)
        return 1
    client = resolve_api_client(args)
    if client is not None:
        data = api_call_or_print(lambda: client.get(_remote_definitions_path(args)))
        if data is None:
            return 1
        match = next((item for item in data.get("roles") or [] if item["id"] == args.definition_id), None)
        if match is None:
            print(f"Unknown role: {args.definition_id}", file=sys.stderr)
            return 1
        fields = dict(match.get("fields") or {})
        fields["backend"] = args.backend
        fields["model"] = args.model
        saved = api_call_or_print(
            lambda: client.put(_remote_item_path(args, args.definition_id), {"fields": fields})
        )
        if saved is None:
            return 1
        print(f"{args.definition_id} for {_label(args)} now uses {args.backend} with {args.model}.")
        return 0

    store = _open(args)
    if store is None:
        return 1
    with store:
        definitions = readable_definitions(store, _scope(args))
        try:
            text = role_with_backend(
                definitions, args.definition_id, args.backend, args.model,
                accept_open_reads=args.accept_open_reads,
            )
            saved = save_role(
                store, _scope(args), text, expected_id=args.definition_id,
                changed_by=acting_name(store), check_model=check_model,
            )
        except DefinitionError as exc:
            print(f"Not saved: {exc}", file=sys.stderr)
            return 1
        print(f"{saved.id} for {_label(args)} now uses {saved.agent.backend} with {saved.agent.model}.")
    return 0


def handle_set(args: argparse.Namespace) -> int:
    if args.workspace == (args.project_id is not None):
        print("Name a project, or pass --workspace for the workspace's defaults, not both.", file=sys.stderr)
        return 1
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Cannot read {args.file}: {exc}", file=sys.stderr)
        return 1
    client = resolve_api_client(args)
    if client is not None:
        try:
            parsed = tomlkit.parse(text)
        except Exception as exc:  # noqa: BLE001
            print(f"Not saved: invalid TOML: {exc}", file=sys.stderr)
            return 1
        section = parsed.get(args.kind)
        definition_id = str(section.get("id") or "").strip() if isinstance(section, dict) else ""
        if not definition_id:
            print(f"Not saved: missing [{args.kind}].id in TOML.", file=sys.stderr)
            return 1
        saved = api_call_or_print(
            lambda: client.put(_remote_item_path(args, definition_id), {"text": text})
        )
        if saved is None:
            return 1
        print_lines(
            f"Saved {args.kind} {definition_id} for {_label(args)}.",
            "The engine uses it from the next task it starts.",
        )
        if args.kind == WORKFLOW:
            items = saved.get("workflows") or []
            _print_warnings(next((item.get("warnings") for item in items if item["id"] == definition_id), None))
        return 0

    store = _open(args)
    if store is None:
        return 1
    with store:
        try:
            if args.kind == ROLE:
                saved = save_role(
                    store, _scope(args), text, changed_by=acting_name(store), check_model=check_model
                )
            else:
                saved = save_workflow(store, _scope(args), text, changed_by=acting_name(store))
        except DefinitionError as exc:
            print(f"Not saved: {exc}", file=sys.stderr)
            return 1
        print_lines(
            f"Saved {args.kind} {saved.id} for {_label(args)}.",
            "The engine uses it from the next task it starts.",
        )
        if args.kind == WORKFLOW:
            _print_warnings(saved.warnings())
    return 0


def handle_reset(args: argparse.Namespace) -> int:
    if args.workspace == (args.project_id is not None):
        print("Name a project, or pass --workspace for the workspace's defaults, not both.", file=sys.stderr)
        return 1
    client = resolve_api_client(args)
    if client is not None:
        data = api_call_or_print(
            lambda: client.delete(_remote_item_path(args, args.definition_id))
        )
        if data is None:
            return 1
        items = data.get("roles" if args.kind == ROLE else "workflows") or []
        shipped_left = any(item["id"] == args.definition_id for item in items)
        print(
            f"{_label(args).capitalize() if args.workspace else args.project_id} uses the shipped {args.kind} {args.definition_id} again."
            if shipped_left
            else f"Removed {args.kind} {args.definition_id} from {_label(args)}."
        )
        return 0

    store = _open(args)
    if store is None:
        return 1
    with store:
        try:
            shipped_left = remove_definition(
                store,
                _scope(args),
                args.kind,
                args.definition_id,
                changed_by=acting_name(store),
            )
        except DefinitionError as exc:
            print(f"Not changed: {exc}", file=sys.stderr)
            return 1
        print(
            f"{_label(args).capitalize() if args.workspace else args.project_id} uses the shipped {args.kind} {args.definition_id} again."
            if shipped_left
            else f"Removed {args.kind} {args.definition_id} from {_label(args)}."
        )
    return 0


def _register(subparsers: argparse._SubParsersAction, kind: str) -> None:
    parser = subparsers.add_parser(
        kind,
        help=f"A project's own {kind}s, or the workspace's defaults with --workspace: list, show, set from a file, reset.",
    )
    commands = parser.add_subparsers(dest=f"{kind}_command", required=True)

    def add(
        name: str,
        help_text: str,
        handler,
        *,
        definition: bool = False,
        file: bool = False,
        json_output: bool = False,
    ):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument(
            "project_id",
            nargs="?",
            help="Project identifier. Leave it out and pass --workspace to work on the workspace's defaults.",
        )
        sub.add_argument(
            "--workspace",
            action="store_true",
            help=f"Act on the workspace's default {kind}s, which every project without its own version uses, "
            "instead of on a project.",
        )
        if definition:
            sub.add_argument("definition_id", help=f"The {kind}'s id.")
        if file:
            sub.add_argument(
                "--file", required=True, help=f"TOML file holding the {kind}, or - for standard input."
            )
        sub.add_argument("--db", help="The database: its postgresql:// address. Defaults to $FOREMAN_DATABASE_URL, else $FOREMAN_DB, else the database `foreman db setup` configured.")
        if json_output:
            add_json_option(sub)
        sub.set_defaults(kind=kind)
        set_handler(sub, handler, f"{kind} {name}")
        return sub

    if kind == ROLE:
        use = add("use", "Select a backend and replace the role's model or ladder with one model.",
                  handle_use, definition=True)
        use.add_argument("--backend", required=True, choices=BACKENDS)
        use.add_argument("--model", required=True)
        use.add_argument("--accept-open-reads", action="store_true", help=(
            "Allow a sandboxed Codex role to read outside its checkout, including the worker user's home."
        ))

    add(
        "list",
        f"List the {kind}s the project runs with and where each comes from.",
        handle_list,
        json_output=True,
    )
    add(
        "show",
        f"Print one {kind} as TOML, the project's own text or the shipped file.",
        handle_show,
        definition=True,
        json_output=True,
    )
    add(
        "set",
        f"Save a {kind} for the project from a TOML file. Its id is the one in the file: "
        f"a shipped id replaces the shipped {kind} for this project, a new id adds one.",
        handle_set,
        file=True,
    )
    add(
        "reset",
        f"Drop the project's own text for one {kind}: a shipped id goes back to the shipped one.",
        handle_reset,
        definition=True,
    )


def register_role(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman role` to the parser."""

    _register(subparsers, ROLE)


def register_workflow(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman workflow` to the parser."""

    _register(subparsers, WORKFLOW)
