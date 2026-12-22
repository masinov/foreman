"""Workers (ADR-0047 section 4).

``foreman worker add|list|change|revoke`` work on the server's own machine, like
``foreman user``. ``foreman worker enrol`` and ``foreman worker run`` are the
other side: they run on the machine that will run the steps, and need only
the server's address.
"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys

from dataclasses import replace

from ..domain.childenv import refuses_database_variable
from ..api.runtime import DEFAULT_DASHBOARD_HOST, DEFAULT_DASHBOARD_PORT
from ..domain.errors import ForemanError
from ..domain.resources import parse_resource_assignment
from ..mutations import MutationError, workers
from ..mutations.resources import set_worker_resources
from ..runner import install_shutdown_handlers, EngineShutdown
from ..services.workers import list_workers
from ..store import ForemanStore
from ..worker import (
    ServerRefused,
    Worker,
    run_until_interrupted,
    WorkerState,
    WorkerStopped,
    call_server,
    read_worker_state,
    remove_worker_state,
    write_worker_state,
)
from ..worker import autostart, control, machine
from ..worker.checkouts import Checkouts, ServerTransport
from ..worker.selfupdate import SelfUpdate, restart_program
from ..program_code import checkout_commit, program_checkout
from ..worker.state import worker_data_dir, worker_state_path
from .acting import acting_name, acting_person
from .machine import set_up_machine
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


def _state_word(worker: dict) -> str:
    if worker["revoked_at"]:
        return "revoked"
    if not worker["enrolled"]:
        return "not enrolled yet"
    seen = f"last seen {worker['last_seen_at']}" if worker["last_seen_at"] else "enrolled, never seen"
    step = worker.get("step")
    if not step:
        doing = f"{seen} | idle"
    else:
        task = (
            " ".join(part for part in (step["task_key"], step["task_title"]) if part)
            or step["task_id"]
            # A step of a sprint's workflow instance has no task.
            or f"sprint {step.get('sprint_id') or step.get('instance_id')}"
        )
        doing = f"{seen} | running a step of {task} ({step['project_id']}) since {step['acquired_at']}"
    update = worker.get("self_update")
    if update:
        doing += f" | self-update {update['outcome'].replace('_', ' ')} at {update['at']}: {update['message']}"
    return doing


def _resource_assignments(args: argparse.Namespace) -> list[tuple[str, int]]:
    """``--resource name=N`` as given, each a name and a number of holders."""

    return [parse_resource_assignment(text) for text in getattr(args, "resource", None) or ()]


def _resources_words(resources: list[dict]) -> str:
    return (
        ", ".join(
            f"{item['name']}={item['holders']}" if item.get("holders") else item["name"]
            for item in resources
        )
        or "none"
    )


def handle_worker_add(args: argparse.Namespace) -> int:
    client = resolve_api_client(args)
    if client is not None:
        if getattr(args, "resource", None):
            print(
                "Worker resources are host-level (ADR-0017): add them on the server's machine.",
                file=sys.stderr,
            )
            return 1
        added = api_call_or_print(
            lambda: client.post(
                "/workers",
                {
                    "name": args.name,
                    "labels": list(args.label or ()),
                    "project_ids": list(args.project or ()),
                },
            )
        )
        if added is None:
            return 1
        worker = added["worker"]
        token = added["enrol_token"]
        print_lines(
            "Worker added",
            f"Worker: {worker['name']}",
            f"Labels: {', '.join(worker['labels']) or 'none'}",
            f"Projects: {', '.join(worker['project_ids']) or 'every project'}",
            "Resources: none",
            "",
            f"  {token}",
            "",
            "This token is shown once and works once, for an hour. On the worker's machine:",
            f"  foreman worker enrol --server {client.server} --token {token}",
            "  foreman worker run",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            added = workers.add_worker(
                store,
                name=args.name,
                labels=args.label or (),
                project_ids=args.project or (),
                resources=_resource_assignments(args),
                actor=acting_name(store),
            )
        except ForemanError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    worker = added.worker
    print_lines(
        "Worker added",
        f"Worker: {worker.name}",
        f"Labels: {', '.join(worker.labels) or 'none'}",
        f"Projects: {', '.join(worker.project_ids) or 'every project'}",
        f"Resources: {_resources_words([{'name': r.name, 'holders': r.holders} for r in added.resources])}",
        "",
        f"  {added.enrol_token}",
        "",
        "This token is shown once and works once, for an hour. On the worker's machine:",
        f"  foreman worker enrol --server <this server's address> --token {added.enrol_token}",
        "  foreman worker run",
    )
    return 0


def handle_worker_list(args: argparse.Namespace) -> int:
    listing = read_or_print(args, list_workers, api_read=lambda api: api.get("/workers"))
    if listing is None:
        return 1
    if getattr(args, "as_json", False):
        print_json(listing)
        return 0
    if not listing["workers"]:
        print_lines("Workers: none.", "Add one: `foreman worker add <name> [--label LABEL]`")
        return 0
    print_lines(
        "Workers",
        *(
            f"- {worker['name']} | labels: {', '.join(worker['labels']) or 'none'} | "
            f"projects: {', '.join(worker['project_ids']) or 'every project'} | "
            f"resources: {_resources_words(worker['resources'])} | {_state_word(worker)}"
            for worker in listing["workers"]
        ),
    )
    return 0


def handle_worker_change(args: argparse.Namespace) -> int:
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            changed = set_worker_resources(
                store,
                args.name,
                holders=_resource_assignments(args),
                drop=args.drop_resource or (),
                person=acting_person(store),
                host_level=True,
                actor=acting_name(store),
            )
        except ForemanError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print_lines(
        "Worker changed",
        f"Worker: {args.name.strip().lower()}",
        f"Resources: {_resources_words([{'name': r.name, 'holders': r.holders} for r in changed])}",
    )
    return 0


def handle_worker_revoke(args: argparse.Namespace) -> int:
    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(f"/workers/{quote_segment(args.name)}/revoke", {})
        )
        if result is None:
            return 1
        print_lines(
            "Worker revoked",
            f"Worker: {result['worker']['name']}",
            "It takes no more steps, a step it was running is lost, and its resources are removed.",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            worker = workers.revoke_worker(store, args.name)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print_lines(
        "Worker revoked",
        f"Worker: {worker.name}",
        "It takes no more steps, a step it was running is lost, and its resources are removed.",
    )
    return 0


def _default_server() -> str:
    return f"http://{DEFAULT_DASHBOARD_HOST}:{DEFAULT_DASHBOARD_PORT}"


def handle_worker_setup(args: argparse.Namespace) -> int:
    return 0 if set_up_machine(install=not args.check, ask=not args.yes) else 1


def handle_worker_enrol(args: argparse.Namespace) -> int:
    server = (args.server or _default_server()).rstrip("/")
    try:
        answer = call_server(server, "POST", "/worker/enrol", {"token": args.token})
    except ServerRefused as exc:
        print(f"foreman: {exc}", file=sys.stderr)
        return 1
    path = write_worker_state(
        WorkerState(
            server=server,
            credential=str(answer["credential"]),
            name=str(answer.get("name") or ""),
            worker_id=str(answer.get("worker_id") or ""),
            shared_disk=bool(args.shared_disk),
        )
    )
    print_lines(
        "This machine is enrolled",
        f"Worker: {answer.get('name')} on {socket.gethostname()}",
        f"Server: {server}",
        f"Kept in: {path}",
        "Checkouts: the server's own (this machine is the server's)"
        if args.shared_disk
        else f"Checkouts: its own, in {worker_data_dir()}",
    )
    if not args.no_setup:
        set_up_machine(install=True, ask=not args.yes)
    print_lines("Start it: `foreman worker run`")
    return 0


def handle_worker_run(args: argparse.Namespace) -> int:
    state = read_worker_state()
    if state is None:
        print(
            "foreman: this machine is not enrolled as a worker. Add it on the server "
            "(`foreman worker add <name>`) and run `foreman worker enrol` here.",
            file=sys.stderr,
        )
        return 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    install_shutdown_handlers()
    lacking = machine.missing_prerequisites()
    if lacking:
        print_lines(
            "This machine lacks " + ", ".join(item.program for item in lacking) + ": a step that "
            "needs one fails. `foreman worker setup` installs what it can."
        )
    self_update = _self_update(args) if args.self_update else None
    print_lines(f"Worker {state.name} is waiting for steps from {state.server}. Ctrl-C stops it.")
    try:
        checkouts = (
            None
            if state.shared_disk
            else Checkouts(worker_data_dir(), ServerTransport(state.server))
        )
        worker = Worker(
            state.server,
            state.credential,
            checkouts=checkouts,
            pass_env=state.pass_env,
            allow_unsandboxed=state.allow_unsandboxed,
            stopped=control.is_stopped,
            self_update=self_update,
        )
        run_until_interrupted(worker, once=args.once)
    except WorkerStopped as exc:
        print(f"foreman: {exc}", file=sys.stderr)
        return 1
    except (EngineShutdown, KeyboardInterrupt):
        print_lines("Worker stopped.")
        return 0
    if worker.restart_wanted:
        print_lines("The worker's checkout was updated: starting it again.")
        return restart_program(_run_arguments(args))
    return 0


def _run_arguments(args: argparse.Namespace) -> list[str]:
    """The arguments ``foreman worker run`` was started with, to start it again."""

    return ["worker", "run", *(["--once"] if args.once else []), "--self-update"]


def _self_update(args: argparse.Namespace) -> SelfUpdate | None:
    """What keeps this worker's checkout at the server's commit; ``None`` when it cannot."""

    checkout = program_checkout()
    commit = checkout_commit(checkout) if checkout is not None else None
    if checkout is None or commit is None:
        print_lines(
            "--self-update does nothing here: this foreman does not run from a git checkout. "
            "Update it by hand."
        )
        return None
    print_lines(
        f"Self-update is on: between steps this worker brings {checkout} to the commit the "
        f"server runs, and starts again. It runs {commit[:10]}."
    )
    return SelfUpdate(checkout, commit)


def handle_worker_stop(args: argparse.Namespace) -> int:
    was = control.is_stopped()
    control.stop()
    print_lines(
        "This machine's worker is stopped." if not was else "This machine's worker was stopped already.",
        "A running worker ends its step, and everything that step started, within a second, "
        "and takes no more.",
        "It stays stopped after a restart. `foreman worker resume` lifts it.",
    )
    return 0


def handle_worker_resume(args: argparse.Namespace) -> int:
    lifted = control.resume()
    print_lines(
        "This machine's worker takes steps again."
        if lifted
        else "This machine's worker was not stopped.",
        "It must be running to take any: `foreman worker run`.",
    )
    return 0


def handle_worker_status(args: argparse.Namespace) -> int:
    state = read_worker_state()
    start_file = autostart.autostart_path()
    print_lines(
        "This machine's worker",
        f"Enrolled: {state.name} at {state.server}" if state else "Enrolled: no",
        "Stopped here: yes (`foreman worker resume` lifts it)"
        if control.is_stopped()
        else "Stopped here: no",
        f"Starts at login: yes ({start_file})"
        if start_file.is_file()
        else "Starts at login: no (`foreman worker install` sets it up)",
        "Runs sandboxed steps without a sandbox where it has none: "
        + ("yes" if state and state.allow_unsandboxed else "no"),
    )
    return 0


def handle_worker_install(args: argparse.Namespace) -> int:
    if read_worker_state() is None:
        print(
            "foreman: this machine is not enrolled as a worker; enrol it first.", file=sys.stderr
        )
        return 1
    path = autostart.install(self_update=args.self_update)
    lines = ["The worker starts when you log in.", f"Written: {path}"]
    if os.name == "nt":
        key = None if args.no_stop_key else autostart.install_stop_key()
        if key is not None:
            lines.append(
                f"{autostart.STOP_KEY.replace('+', ' + ').title()} stops it from anywhere "
                f"(a Start Menu shortcut: {key})."
            )
        elif not args.no_stop_key:
            lines.append("The stop key could not be set up; `foreman worker stop` still works.")
    else:
        lines.append(
            "Enable it: `systemctl --user daemon-reload && systemctl --user enable --now "
            "foreman-worker`"
        )
    lines.append(
        "A worker you stopped (`foreman worker stop`) starts stopped. "
        "`foreman worker uninstall` removes this."
    )
    print_lines(*lines)
    return 0


def handle_worker_uninstall(args: argparse.Namespace) -> int:
    removed = autostart.uninstall()
    key = autostart.remove_stop_key() if os.name == "nt" else False
    print_lines(
        "The worker no longer starts at login."
        if removed
        else "The worker was not set to start at login.",
        "The stop key was removed." if key else "",
        "" if os.name == "nt" or not removed else "Disable it: `systemctl --user disable --now foreman-worker`",
    )
    return 0


def handle_worker_allow_unsandboxed(args: argparse.Namespace) -> int:
    state = read_worker_state()
    if state is None:
        print("foreman: this machine is not enrolled as a worker.", file=sys.stderr)
        return 1
    allow = not args.off
    if allow != state.allow_unsandboxed:
        write_worker_state(replace(state, allow_unsandboxed=allow))
    if allow:
        print(
            "This worker runs a step that should be sandboxed without the sandbox, when this "
            "machine has none and the step's project allows it "
            "(sandboxed_steps_run_on=worker_unsandboxed). Such a step, a code review for one, "
            "then reaches what you reach on this machine."
        )
    else:
        print("This worker never runs a step that should be sandboxed without its sandbox.")
    print("`foreman worker run` reads this when it starts: restart it.")
    return 0


def handle_worker_pass_env(args: argparse.Namespace) -> int:
    state = read_worker_state()
    if state is None:
        print("foreman: this machine is not enrolled as a worker.", file=sys.stderr)
        return 1
    refused = [name for name in args.names if refuses_database_variable(name)]
    if refused:
        print(
            f"foreman: {', '.join(refused)} holds a database's location and is never given to a step.",
            file=sys.stderr,
        )
        return 1
    names = [name for name in state.pass_env if name not in set(args.remove or [])]
    names += [name for name in args.names if name not in names]
    if tuple(names) != state.pass_env:
        write_worker_state(replace(state, pass_env=tuple(names)))
    print_lines(
        "Variables of this machine given to every step:",
        *(
            f"- {name}" + ("" if name in os.environ else " (not set in this shell)")
            for name in names
        ),
        *([] if names else ["- none"]),
        "A running worker reads the list when it starts: restart `foreman worker run`."
        if tuple(names) != state.pass_env
        else "",
    )
    return 0


def handle_worker_forget(args: argparse.Namespace) -> int:
    removed = remove_worker_state()
    print_lines(
        f"Removed {worker_state_path()}." if removed else "This machine was not enrolled.",
        "Revoke it on the server too: `foreman worker revoke <name>`." if removed else "",
    )
    return 0


def handle_check_codex(args: argparse.Namespace) -> int:
    """Print model names only. Account details stay on the worker."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from ..runner import CodexRunner

    try:
        with TemporaryDirectory() as directory:
            models = CodexRunner().available_models(Path(directory))
    except ForemanError as exc:
        print(f"Codex check failed: {exc}", file=sys.stderr)
        return 1
    if args.model and args.model not in models:
        print("The requested model is absent from this worker's Codex catalog.", file=sys.stderr)
        return 1
    print("Codex account and model catalog available.")
    if not args.model:
        print("\n".join(models))
    return 0


def handle_check_agy(args: argparse.Namespace) -> int:
    """Say whether agy is signed in on this machine, and list its models; no turn is spent."""
    from ..runner import AgyRunner

    try:
        models = AgyRunner().available_models()
    except ForemanError as exc:
        print(f"agy check failed: {exc}", file=sys.stderr)
        return 1
    if args.model and args.model not in models:
        print("The requested model is not among the models agy offers on this machine.", file=sys.stderr)
        return 1
    print("agy is signed in and offers these models.")
    if not args.model:
        print("\n".join(models))
    return 0


def register_worker(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman worker` to the parser."""

    parser = subparsers.add_parser(
        "worker", help="Manage and run workers: the programs that run steps for the server."
    )
    commands = parser.add_subparsers(dest="worker_command")
    parser.set_defaults(handler=None, command_path="worker")
    server_db = f"The server's database. {DB_OPTION_NOTE}"

    add = commands.add_parser("add", help="Add a worker and print its one-time enrol token.")
    add.add_argument("name", help="A name for it, such as the machine's.")
    add.add_argument(
        "--label",
        action="append",
        help="What the machine offers (`windows`, `gpu`); repeatable. A project's steps go "
        "only to a worker with every label the project asks for.",
    )
    add.add_argument(
        "--project",
        action="append",
        help="A project it may serve; repeatable. Without one it serves every project.",
    )
    add.add_argument(
        "--resource",
        action="append",
        metavar="NAME=N",
        help="A resource of the machine Foreman counts, and how many may hold it at once "
        "(`screen=1`); repeatable.",
    )
    add_db_option(add, help_text=server_db)
    set_handler(add, handle_worker_add, "worker add")

    change = commands.add_parser("change", help="Change a worker's resources.")
    change.add_argument("name", help="The worker's name.")
    change.add_argument(
        "--resource",
        action="append",
        metavar="NAME=N",
        help="Give it a resource Foreman counts, or a new number for one it has; repeatable.",
    )
    change.add_argument(
        "--drop-resource", action="append", metavar="NAME", help="Take a resource away; repeatable."
    )
    add_db_option(change, help_text=server_db)
    set_handler(change, handle_worker_change, "worker change")

    check = commands.add_parser("check-codex", help="Check local Codex sign-in and list available models.")
    check.add_argument("--model", help="Check one model against the catalog without spending a turn.")
    set_handler(check, handle_check_codex, "worker check-codex")

    check_agy = commands.add_parser(
        "check-agy", help="Check that agy (the Antigravity CLI) is signed in, and list its models."
    )
    check_agy.add_argument("--model", help="Check one model against agy's list without spending a turn.")
    set_handler(check_agy, handle_check_agy, "worker check-agy")

    listing = commands.add_parser("list", help="List the server's workers.")
    add_json_option(listing)
    add_db_option(listing, help_text=server_db)
    set_handler(listing, handle_worker_list, "worker list")

    revoke = commands.add_parser(
        "revoke", help="End a worker: it takes no more steps and the one it runs is lost."
    )
    revoke.add_argument("name", help="The worker's name.")
    add_db_option(revoke, help_text=server_db)
    set_handler(revoke, handle_worker_revoke, "worker revoke")

    enrol = commands.add_parser(
        "enrol", help="On the worker's machine: exchange the one-time token for its credential."
    )
    enrol.add_argument("--server", help="The server's address (http://127.0.0.1:8080 by default).")
    enrol.add_argument("--token", required=True, help="The token `foreman worker add` printed.")
    enrol.add_argument(
        "--shared-disk",
        action="store_true",
        help="This machine is the server's own: work in the server's checkouts. Without it "
        "the worker keeps its own clones and checkouts, and commits travel as git bundles.",
    )
    enrol.add_argument(
        "--yes", action="store_true", help="Install what the machine lacks without asking first."
    )
    enrol.add_argument(
        "--no-setup", action="store_true", help="Do not check what the machine has installed."
    )
    set_handler(enrol, handle_worker_enrol, "worker enrol")

    setup = commands.add_parser(
        "setup",
        help="On the worker's machine: install the programs a worker needs (git, and the "
        "sandbox's bubblewrap and socat) with the machine's package manager.",
    )
    setup.add_argument("--check", action="store_true", help="Only say what is missing.")
    setup.add_argument("--yes", action="store_true", help="Install without asking first.")
    set_handler(setup, handle_worker_setup, "worker setup")

    run = commands.add_parser("run", help="On the worker's machine: take steps and run them.")
    run.add_argument("--once", action="store_true", help="Run one step, then stop.")
    run.add_argument(
        "--self-update",
        action="store_true",
        help="Between steps, when the server runs a newer commit of Foreman, `git pull --ff-only` "
        "this checkout, run the install step and start again. Never with local changes.",
    )
    set_handler(run, handle_worker_run, "worker run")

    stop = commands.add_parser(
        "stop",
        help="On the worker's machine: end the running step now and take no more, also after "
        "a restart, until `foreman worker resume`.",
    )
    set_handler(stop, handle_worker_stop, "worker stop")
    resume = commands.add_parser(
        "resume", help="On the worker's machine: let a stopped worker take steps again."
    )
    set_handler(resume, handle_worker_resume, "worker resume")
    status = commands.add_parser(
        "status",
        help="On the worker's machine: whether it is enrolled, stopped, and starts at login.",
    )
    set_handler(status, handle_worker_status, "worker status")
    install = commands.add_parser(
        "install",
        help="On the worker's machine: start the worker when you log in. Never set up unless "
        "you run this; for a machine kept for Foreman.",
    )
    install.add_argument(
        "--no-stop-key",
        action="store_true",
        help="Windows: do not add the keyboard shortcut that stops the worker.",
    )
    install.add_argument(
        "--self-update",
        action="store_true",
        help="Start it with `foreman worker run --self-update`.",
    )
    set_handler(install, handle_worker_install, "worker install")
    uninstall = commands.add_parser(
        "uninstall", help="On the worker's machine: stop starting the worker at login."
    )
    set_handler(uninstall, handle_worker_uninstall, "worker uninstall")

    pass_env = commands.add_parser(
        "pass-env",
        help="On the worker's machine: name variables of this machine that every step's "
        "harness is started with (where a program is installed). Without a name, lists them.",
    )
    pass_env.add_argument("names", nargs="*", help="Variables to add, by name.")
    pass_env.add_argument("--remove", action="append", help="A variable to stop passing; repeatable.")
    set_handler(pass_env, handle_worker_pass_env, "worker pass-env")
    unsandboxed = commands.add_parser(
        "allow-unsandboxed",
        help="On the worker's machine: let a step that should be sandboxed run without the "
        "sandbox, where this machine has none and the project allows it. Off unless set.",
    )
    unsandboxed.add_argument("--off", action="store_true", help="Take the permission back.")
    set_handler(unsandboxed, handle_worker_allow_unsandboxed, "worker allow-unsandboxed")

    forget = commands.add_parser(
        "forget", help="On the worker's machine: remove its credential from this machine."
    )
    set_handler(forget, handle_worker_forget, "worker forget")
