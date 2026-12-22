"""``foreman pause``, ``resume``, ``block`` and ``unblock`` (ADR-0043).

A user's holds on work. Pause and Resume act on a task (``--task``), on
every unfinished task of a sprint (``--sprint``) or on the whole workspace
(``--all``); ``--now`` makes a Pause a Stop, which cuts the running step.
Block and Unblock act on a sprint or the workspace; a task's own Block is
``foreman task block``.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from typing import Any

from ..mutations import MutationError, Mutations
from ..store import ForemanStore
from .remote import api_call_or_print, quote_segment, resolve_api_client
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    cli_mutations,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    resolve_sprint_or_print,
    resolve_task_or_print,
    set_handler,
)


def _target(
    store: ForemanStore, args: argparse.Namespace, *, tasks: bool
) -> tuple[str, Any] | None:
    """What the command names: ``("all", None)``, ``("sprint", s)`` or ``("task", t)``."""

    chosen = [name for name in ("task", "sprint", "all") if getattr(args, name, None)]
    if len(chosen) != 1:
        options = "--task, --sprint or --all" if tasks else "--sprint or --all"
        print(f"Name one of {options}.", file=sys.stderr)
        return None
    if args.all:
        return ("all", None)
    if not args.project_id:
        print("Name the project.", file=sys.stderr)
        return None
    project = resolve_project_or_print(store, args.project_id)
    if project is None:
        return None
    if getattr(args, "task", None):
        task = resolve_task_or_print(store, args.task, project_id=project.id)
        if task is None:
            return None
        if task.project_id != project.id:
            print(f"Task {args.task} is not in project {project.id}.", file=sys.stderr)
            return None
        return ("task", task)
    sprint = resolve_sprint_or_print(store, args.sprint)
    if sprint is None:
        return None
    if sprint.project_id != project.id:
        print(f"Sprint {args.sprint} is not in project {project.id}.", file=sys.stderr)
        return None
    return ("sprint", sprint)


def _run(
    args: argparse.Namespace,
    *,
    tasks: bool,
    act: Callable[[Mutations, str, Any], list[str]],
) -> int:
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        target = _target(store, args, tasks=tasks)
        if target is None:
            return 1
        scope, record = target
        try:
            lines = act(cli_mutations(store), scope, record)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print_lines(*lines)
    return 0


def _keys(keys: list[str]) -> str:
    return ", ".join(keys) if keys else "none"


def _engine_lines(store: ForemanStore, project_ids: list[str]) -> list[str]:
    """Who will run work just released: each project's engine, or how to start one.

    Lifting a hold only lets work run; it starts nothing. With no engine on a
    project the released work waits, so the command says so and names the
    command that starts one (FOR-F5).
    """

    lines: list[str] = []
    for project_id in dict.fromkeys(project_ids):
        lock = store.get_engine_lock(project_id)
        if lock is not None and not lock.is_expired():
            lines.append(f"Engine on project {project_id}: {lock.holder_id}")
            continue
        silent = (
            f" (its last engine, {lock.holder_id}, has not been heard from "
            f"since {lock.heartbeat_at})"
            if lock is not None
            else ""
        )
        lines.append(
            f"No engine is running on project {project_id}{silent}, so nothing "
            f"runs yet. Start one: `foreman serve {project_id}`."
        )
    return lines


def _remote_run(args: argparse.Namespace, *, tasks: bool, action: str) -> int:
    client = resolve_api_client(args)
    assert client is not None
    chosen = [name for name in ("task", "sprint", "all") if getattr(args, name, None)]
    if len(chosen) != 1:
        options = "--task, --sprint or --all" if tasks else "--sprint or --all"
        print(f"Name one of {options}.", file=sys.stderr)
        return 1
    if not args.all and not args.project_id:
        print("Name the project.", file=sys.stderr)
        return 1

    if action == "pause":
        endpoint = "stop" if args.now else "pause"
        body: dict[str, Any] = {} if args.now else {"mode": "finish_step"}
    elif action == "block":
        endpoint = "block"
        body = {"reason": args.reason}
    else:
        endpoint = action
        body = {}

    if args.all:
        path = f"/workspace/{endpoint}"
    elif getattr(args, "task", None):
        path = f"/tasks/{quote_segment(args.task)}/{endpoint}"
    else:
        path = f"/sprints/{quote_segment(args.sprint)}/{endpoint}"

    result = api_call_or_print(lambda: client.post(path, body))
    if result is None:
        return 1

    if action == "pause":
        verb = "Stopped" if args.now else "Paused"
        keys = result.get("task_keys") or (
            [result.get("task_key") or result.get("id")] if result.get("id") else []
        )
        tail = (
            "The running step is cut now and runs again on resume."
            if args.now
            else "A running step finishes first; nothing after it starts until resumed."
        )
        print_lines(f"{verb}: {_keys(keys)}", tail)
    elif action == "resume":
        keys = result.get("task_keys") or (
            [result.get("task_key") or result.get("id")] if result.get("id") else []
        )
        print_lines(f"Resumed: {_keys(keys)}")
    elif action == "block":
        if args.all:
            print_lines(f"Blocked the workspace: {args.reason.strip()}")
        else:
            print_lines(f"Blocked sprint {args.sprint}: {args.reason.strip()}")
    elif action == "unblock":
        if args.all:
            print_lines("Unblocked the workspace. Pauses and sprint blocks stay.")
        else:
            print_lines(f"Unblocked sprint {args.sprint}. Tasks paused one by one stay paused.")
    return 0


def handle_pause(args: argparse.Namespace) -> int:
    """Handle ``foreman pause``."""

    if resolve_api_client(args) is not None:
        return _remote_run(args, tasks=True, action="pause")

    mode = "now" if args.now else "finish_step"
    verb = "Stopped" if args.now else "Paused"

    def act(mutations: Mutations, scope: str, record: Any) -> list[str]:
        if scope == "task":
            task = mutations.pause_task(record, mode=mode)
            keys = [task.task_key or task.id]
        elif scope == "sprint":
            keys = mutations.pause_sprint(record, mode=mode).task_keys
        else:
            keys = mutations.pause_all(mode=mode).task_keys
        tail = (
            "The running step is cut now and runs again on resume."
            if args.now
            else "A running step finishes first; nothing after it starts until resumed."
        )
        return [f"{verb}: {_keys(keys)}", tail]

    return _run(args, tasks=True, act=act)


def handle_resume(args: argparse.Namespace) -> int:
    """Handle ``foreman resume``."""

    if resolve_api_client(args) is not None:
        return _remote_run(args, tasks=True, action="resume")

    def act(mutations: Mutations, scope: str, record: Any) -> list[str]:
        if scope == "task":
            tasks: tuple[Any, ...] = (mutations.resume_task(record),)
        elif scope == "sprint":
            tasks = mutations.resume_sprint(record).tasks
        else:
            tasks = mutations.resume_all().tasks
        keys = [task.task_key or task.id for task in tasks]
        return [
            f"Resumed: {_keys(keys)}",
            *_engine_lines(mutations.store, [task.project_id for task in tasks]),
        ]

    return _run(args, tasks=True, act=act)


def handle_block(args: argparse.Namespace) -> int:
    """Handle ``foreman block``."""

    if resolve_api_client(args) is not None:
        return _remote_run(args, tasks=False, action="block")

    def act(mutations: Mutations, scope: str, record: Any) -> list[str]:
        if scope == "sprint":
            mutations.block_sprint(record, args.reason)
            return [f"Blocked sprint {record.id}: {args.reason.strip()}"]
        mutations.block_all(args.reason)
        return [f"Blocked the workspace: {args.reason.strip()}"]

    return _run(args, tasks=False, act=act)


def handle_unblock(args: argparse.Namespace) -> int:
    """Handle ``foreman unblock``."""

    if resolve_api_client(args) is not None:
        return _remote_run(args, tasks=False, action="unblock")

    def act(mutations: Mutations, scope: str, record: Any) -> list[str]:
        if scope == "sprint":
            mutations.unblock_sprint(record)
            return [
                f"Unblocked sprint {record.id}. Tasks paused one by one stay paused.",
                *_engine_lines(mutations.store, [record.project_id]),
            ]
        mutations.unblock_all()
        return ["Unblocked the workspace. Pauses and sprint blocks stay."]

    return _run(args, tasks=False, act=act)


def _add_target(parser: argparse.ArgumentParser, *, tasks: bool) -> None:
    parser.add_argument(
        "project_id", nargs="?", help="Project identifier (not needed with --all)."
    )
    if tasks:
        parser.add_argument("--task", help="A task id or key (FOR-56).")
    parser.add_argument("--sprint", help="A sprint id.")
    parser.add_argument("--all", action="store_true", help="The whole workspace.")
    add_db_option(
        parser,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )


def register_holds(subparsers: argparse._SubParsersAction) -> None:
    """Add ``foreman pause``, ``resume``, ``block`` and ``unblock`` to the parser."""

    pause = subparsers.add_parser(
        "pause",
        help=(
            "Pause work: a running step finishes, then nothing after it starts. "
            "--now stops it: the step is cut."
        ),
    )
    _add_target(pause, tasks=True)
    pause.add_argument(
        "--now",
        action="store_true",
        help="Stop: cut the running step now; it runs again on resume.",
    )
    set_handler(pause, handle_pause, "pause")

    resume = subparsers.add_parser(
        "resume", help="Lift pauses on a task, a sprint's tasks, or every task. Blocks stay."
    )
    _add_target(resume, tasks=True)
    set_handler(resume, handle_resume, "resume")

    block = subparsers.add_parser(
        "block",
        help=(
            "Block a sprint or the workspace: nothing under it runs until unblocked. "
            "A task: `foreman task block`."
        ),
    )
    _add_target(block, tasks=False)
    block.add_argument("--reason", required=True, help="Why; shown wherever it holds work.")
    set_handler(block, handle_block, "block")

    unblock = subparsers.add_parser(
        "unblock", help="Lift the block on a sprint or the workspace."
    )
    _add_target(unblock, tasks=False)
    set_handler(unblock, handle_unblock, "unblock")
