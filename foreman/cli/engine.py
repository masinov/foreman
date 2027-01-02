"""Running Foreman: run, serve, the engine commands, and the dashboard."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..api.runtime import DEFAULT_FRONTEND_DEV_URL, run_dashboard_server
from ..api.sessions import PLAIN_HTTP_HOSTS_VARIABLE
from ..definitions.roles import BACKENDS
from ..definitions.usable import project_unusable, unusable_message
from ..domain.errors import DatabaseCopyError, EngineCommandInterrupt
from ..engine.ci_watch import CiWatch
from ..engine.errors import OrchestratorError
from ..engine.lock import EngineBusyError, EngineLock
from ..engine.orchestrator import ForemanOrchestrator
from ..engine.resident.base import DEFAULT_POLL_SECONDS
from ..engine.resident import ResidentEngine
from ..engine.resident.new_code import watch_this_program
from ..engine.resident.serve import serve_project
from ..engine.results import UNUSABLE_DEFINITIONS
from ..history.logs import configure_json_logging
from ..notifications.delivery import (
    NotificationDeliveryWorker,
)
from ..runner.process import EngineShutdown, held_shutdown, install_shutdown_handlers
from ..services import Services
from ..store import ForemanStore, SchemaVersionError, redacted_address
from ..worker.selfupdate import restart_program
from .acting import acting_name, acting_person
from .common import (
    read_or_print,
    DB_OPTION_NOTE,
    EXIT_QUOTA_EXHAUSTED,
    EXIT_SCHEMA_REFUSED,
    add_db_option,
    add_json_option,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    resolve_task_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client


#: Tells a `foreman serve` that it is the engine before it, started again on
#: newer code. A variable, not an option: the new code may not know it.
CONTINUES_ENV = "FOREMAN_ENGINE_CONTINUES"


def _refused_on_a_copy(store: ForemanStore) -> bool:
    """Whether the database is a copy, which no engine runs on; says so when it is.

    Asked before anything else is read: a refusal further on (the schema's)
    writes to the project's log, which is in the real checkout.
    """

    try:
        store.refuse_on_a_copy()
    except DatabaseCopyError as exc:
        print(str(exc), file=sys.stderr)
        return True
    return False


def handle_run(args: argparse.Namespace) -> int:
    """Handle ``foreman run``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    if getattr(args, "json_logs", False):
        configure_json_logging()

    with ForemanStore(db_path) as store:
        if _refused_on_a_copy(store):
            return EXIT_SCHEMA_REFUSED
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1

        orchestrator = ForemanOrchestrator(store)
        # One engine per project: a one-shot run and a resident `foreman serve`
        # would otherwise pick different tasks in the same checkout.
        lock = EngineLock(
            store=store,
            project_id=project.id,
            holder_id=orchestrator.holder_id,
        )
        try:
            lock.acquire()
        except EngineBusyError as exc:
            print(str(exc), file=sys.stderr)
            return 1

        install_shutdown_handlers()
        # While this run holds the project it is the only process that can act
        # on a `shutdown` or a `steer_task`, so it answers engine commands the
        # way a resident engine does. It ends after its pass, so it takes no
        # run requests. A user's holds on the work (ADR-0043) hold it as they
        # hold any engine.
        commands = ResidentEngine(
            store=store,
            project_id=project.id,
            orchestrator=orchestrator,
            lock=lock,
            accepts_run_requests=False,
        )
        try:
            commands.attach()
            result = orchestrator.run_project(project.id, task_id=args.task)
        except EngineCommandInterrupt as exc:
            commands.settle_interrupt(exc)
            command = exc.command
            who = (
                f"engine command `{command.command}` from {command.requested_by}"
                if command is not None
                else f"a Stop from {getattr(exc, 'requested_by', None) or 'a user'}"
            )
            print(
                f"Run stopped by {who}. The process was terminated and its run "
                "settled as killed.",
                file=sys.stderr,
            )
            return 130
        except (EngineShutdown, KeyboardInterrupt) as exc:
            if lock.lost:
                print(
                    f"Run stopped: {lock.lost_reason}",
                    file=sys.stderr,
                )
                return 1
            reason = str(exc) or "interrupted"
            print(
                f"Run stopped: {reason} Agent processes were terminated; the active "
                "task keeps its resume point and its lease was released.",
                file=sys.stderr,
            )
            return 130
        except OrchestratorError as exc:
            print(f"Failed to run project: {exc}", file=sys.stderr)
            return 1
        finally:
            lock.release()
        # A one-shot run has no later pass to send from, so it drains once
        # here. Anything a destination refuses is left queued with its backoff
        # intact for the next `foreman run` or a resident `foreman serve`; a
        # notification is never worth failing a completed run over, so this
        # sits after the lock is released and outside the run's exit paths.
        delivered = NotificationDeliveryWorker(store).drain(project.id)
        db_path = store.db_path

    print_lines(
        "Run",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {project.id} | {project.name}",
        (f"Scope: task {args.task}" if args.task is not None else "Scope: project"),
        (
            "Executed tasks: " + ", ".join(result.executed_task_ids)
            if result.executed_task_ids
            else "Executed tasks: none"
        ),
        (
            "Blocked tasks: " + ", ".join(result.blocked_task_ids)
            if result.blocked_task_ids
            else "Blocked tasks: none"
        ),
        f"Stop reason: {result.stop_reason}",
        *([f"Why: {result.detail}"] if result.detail else []),
        *(
            [
                f"Notifications: {delivered.delivered} delivered, "
                f"{delivered.retrying} retrying, {delivered.failed} failed"
            ]
            if delivered.did_work
            else []
        ),
        *(
            [
                f"Spent usage window: {result.backend or 'unknown backend'}",
                f"Retry after: {result.retry_after or 'unknown'}",
                "The paused task keeps its resume point; run again once the backend quota resets.",
            ]
            if result.stop_reason == "quota_exhausted"
            else []
        ),
    )
    if result.stop_reason == "quota_exhausted":
        return EXIT_QUOTA_EXHAUSTED
    return 1 if result.stop_reason == UNUSABLE_DEFINITIONS else 0


def _log_schema_refusal(db_path, project_id: str, message: str) -> None:
    """Write a refused schema to the worker's log (``serve.log``), as well as stderr.

    Under systemd stderr is only the journal. The log is in the project's
    context directory when the project can be read; a schema that is not the
    code's may not allow that, so it falls back to the default one beside the
    database. Best effort: a log that cannot be written changes nothing.
    """

    from datetime import datetime, timezone

    from ..engine.control import SERVE_LOG_NAME, serve_log_path
    from ..repo.context import DEFAULT_CONTEXT_DIR

    try:
        with ForemanStore(db_path) as store:
            log_path = serve_log_path(store.get_project(project_id))
    except Exception:  # noqa: BLE001 - the schema may not be readable
        log_path = Path.cwd() / DEFAULT_CONTEXT_DIR / SERVE_LOG_NAME
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).isoformat()
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} foreman serve {project_id}: refused: {message}\n")
    except OSError:
        pass


def handle_serve(args: argparse.Namespace) -> int:
    """Handle ``foreman serve``.

    Thin by design: everything about the loop, the lock, and the waiting lives
    in ``foreman.engine.resident.base``. This function resolves arguments, turns on JSON
    logging (the resident engine has no terminal to print to), and maps the
    result to an exit code.
    """

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    if args.poll_seconds <= 0:
        print("--poll-seconds must be greater than zero.", file=sys.stderr)
        return 1

    if args.check:
        return _check_serve(args, db_path)

    configure_json_logging()
    continues = os.environ.pop(CONTINUES_ENV, "") == "1"
    # Before anything else is loaded: what the checkout holds now is what runs.
    code_watch = None if args.once else watch_this_program(_serve_arguments(args))

    with ForemanStore(db_path) as store:
        if _refused_on_a_copy(store):
            return EXIT_SCHEMA_REFUSED
        try:
            store.check_schema()
        except SchemaVersionError as exc:
            print(str(exc), file=sys.stderr)
            _log_schema_refusal(db_path, args.project_id, str(exc))
            return EXIT_SCHEMA_REFUSED
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1

        install_shutdown_handlers()
        try:
            result = serve_project(
                store=store,
                project_id=project.id,
                poll_seconds=args.poll_seconds,
                once=args.once,
                code_watch=code_watch,
                ci_watch=None if args.once else CiWatch(db_path, project.id),
                continues=continues,
            )
        except EngineBusyError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    # A stop asked for since the engine ended (while it gave back the lock)
    # is honoured too: it is not started again.
    if result.stop_reason == "new_code" and held_shutdown() is None:
        # The lock is released and the store closed: the same process id
        # goes on as the new code, so a service manager sees no stop.
        os.environ[CONTINUES_ENV] = "1"
        return restart_program(_serve_arguments(args))
    return result.exit_code


def _serve_arguments(args: argparse.Namespace) -> list[str]:
    """The arguments this ``foreman serve`` was started with, to start it again."""

    return [
        "serve",
        args.project_id,
        "--poll-seconds",
        str(args.poll_seconds),
        *(["--db", args.db] if args.db else []),
    ]


def _check_serve(args: argparse.Namespace, db_path: str) -> int:
    """``foreman serve --check``: whether the engine would start. Starts and writes nothing.

    A running engine asks this of newer code before it restarts onto it.
    """

    with ForemanStore(db_path) as store:
        if _refused_on_a_copy(store):
            return EXIT_SCHEMA_REFUSED
        try:
            store.check_schema()
        except SchemaVersionError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_SCHEMA_REFUSED
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        # It would start, and run nothing: a running engine that can work goes on instead.
        found = project_unusable(store, project)
        if found:
            print(" ".join(unusable_message(found).split()), file=sys.stderr)
            return 1
    print(f"The engine of {project.id} would start.")
    return 0


def handle_dashboard(args: argparse.Namespace) -> int:
    """Handle ``foreman dashboard``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    try:
        run_dashboard_server(
            db_path=db_path,
            host=args.host,
            port=args.port,
            frontend_mode=args.frontend_mode,
            frontend_dev_url=args.frontend_dev_url,
            reload=args.reload,
            allowed_origins=tuple(args.allowed_origins),
            allow_remote_manager=args.allow_remote_manager,
            plain_http_hosts=_plain_http_hosts_setting(args.plain_http_hosts),
        )
    except SchemaVersionError as exc:
        print(f"Dashboard not started: {exc}", file=sys.stderr)
        return EXIT_SCHEMA_REFUSED
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Failed to start dashboard: {exc}", file=sys.stderr)
        return 1
    return 0


def _plain_http_hosts_setting(flags: list[str]) -> tuple[str, ...]:
    """``--plain-http-host`` when given, else the environment variable's list."""

    if flags:
        return tuple(flags)
    return (os.environ.get(PLAIN_HTTP_HOSTS_VARIABLE, ""),)


def _format_command_row(command: dict) -> str:
    parts = [
        f"- [{command['status']}] {command['command']}",
        f"id={command['id']}",
        f"by={command['requested_by']}",
        f"at={command['requested_at']}",
    ]
    if command["task_id"]:
        parts.insert(2, f"task={command['task_id']}")
    if command.get("backend"):
        parts.insert(2, f"backend={command['backend']}")
    line = " | ".join(parts)
    if command["result_detail"]:
        line = f"{line}\n    {command['result_detail']}"
    return line


def handle_engine_status(args: argparse.Namespace) -> int:
    """Handle ``foreman engine status``."""

    status = read_or_print(
        args,
        lambda store: Services(store).reports.engine(args.project_id, command_limit=args.limit),
        api_read=lambda api: api.get(
            f"/projects/{quote_segment(args.project_id)}/engine/status",
            {"limit": args.limit},
        ),
    )
    if status is None:
        return 1
    if getattr(args, "as_json", False):
        print_json(
            {
                **{
                    key: value
                    for key, value in status.items()
                    if key not in ("project_name", "acquired_at", "running_tasks")
                },
                "running_task_ids": [task["id"] for task in status["running_tasks"]],
            }
        )
        return 0

    lines = [
        "Engine status",
        f"Database: {redacted_address(str(status['database']))}",
        f"Project: {status['project_id']} | {status['project_name']}",
    ]
    if not status["resident"]:
        lines.append("Resident engine: none (no engine holds this project)")
    else:
        age = status["heartbeat_age_seconds"]
        age_text = "unknown" if age is None else f"{age:.0f}s ago"
        state = "running"
        if status["lease_expired"]:
            state = "stale lease (no heartbeat since it expired)"
        lines.extend(
            [
                f"Resident engine: {status['holder_id']}",
                f"State: {state}",
                f"Heartbeat: {age_text} (at {status['heartbeat_at']})",
                f"Acquired: {status['acquired_at']} | Lease expires: {status['lease_expires_at']}",
            ]
        )
    if status["running_tasks"]:
        lines.append(
            "Current task: "
            + ", ".join(f"{task['id']} | {task['title']}" for task in status["running_tasks"])
        )
    else:
        lines.append("Current task: none")
    # A server older than this program does not say.
    unusable = status.get("unusable_definitions")
    if unusable:
        lines.append(f"Held: {unusable['message']}")
    spent = status.get("day_limit")
    if spent:
        lines.append(f"Held: {spent['message']}")
    waits = status["backend_waits"]
    if waits:
        lines.append("Spent usage windows:")
        for wait in waits:
            lines.append(
                f"- {wait['backend']} until {wait['until']}"
                + (f" (it said it resets at {wait['retry_after']})" if wait["retry_after"] else "")
            )
            steps = wait["steps"]
            if steps:
                lines.extend(
                    f"    waits: {step['task_key'] or step['task_id']} {step['step']} | {step['title']}"
                    for step in steps
                )
            else:
                lines.append("    waits: no step of the active sprint now")
        lines.append(
            "  Their steps wait; other backends' steps run. "
            "`foreman engine retry [--backend NAME]` tries them now."
        )
    elif status["resident"]:
        lines.append("Spent usage windows: none")

    commands = status["commands"]
    lines.append(f"Recent commands ({len(commands)}):")
    if not commands:
        lines.append("- none")
    lines.extend(_format_command_row(command) for command in commands)
    print_lines(*lines)
    return 0

def handle_engine_command(args: argparse.Namespace) -> int:
    """Handle every ``foreman engine`` verb that enqueues a command."""

    client = resolve_api_client(args)
    if client is not None:
        pid = quote_segment(args.project_id)
        command_name = args.engine_command_name
        task_id = getattr(args, "task_id", None)
        backend = getattr(args, "backend", None)
        if command_name == "run_task":
            result = api_call_or_print(
                lambda: client.post(
                    f"/projects/{pid}/agent/start",
                    {"task_id": task_id, "requested_by": args.by},
                )
            )
        else:
            result = api_call_or_print(
                lambda: client.post(
                    f"/projects/{pid}/engine/commands",
                    {
                        "command": command_name,
                        "requested_by": args.by,
                        "backend": backend,
                    },
                )
            )
        if result is None:
            return 1
        command = result.get("command") or result
        lines = [
            f"Queued engine command: {command.get('command', command_name)}",
            f"Server: {client.server}",
            f"Project: {args.project_id}",
            f"Command id: {command.get('id')}",
            f"Requested by: {command.get('requested_by')}",
        ]
        if command.get("task_id"):
            lines.append(f"Task: {command['task_id']}")
        if command.get("backend"):
            lines.append(f"Backend: {command['backend']}")
        print_lines(*lines)
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    task_id = getattr(args, "task_id", None)
    resolved_task_id: str | None = None
    with ForemanStore(db_path) as store:
        store.initialize()
        # Signed in, the command is the person's; --by names one only otherwise.
        requested_by = (
            acting_name(store) if acting_person(store) is not None else args.by or acting_name(store)
        )
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        if task_id is not None:
            task = resolve_task_or_print(store, task_id, project_id=project.id)
            if task is None:
                return 1
            if task.project_id != project.id:
                print(
                    f"Task {task_id} belongs to project {task.project_id}, "
                    f"not {project.id}.",
                    file=sys.stderr,
                )
                return 1
            resolved_task_id = task.id
        resident = store.get_engine_lock(project.id)
        command = store.enqueue_engine_command(
            project_id=project.id,
            command=args.engine_command_name,
            requested_by=requested_by,
            task_id=resolved_task_id,
            backend=getattr(args, "backend", None),
        )
        db_path = store.db_path

    lines = [
        f"Queued engine command: {command.command}",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {project.id} | {project.name}",
        f"Command id: {command.id}",
        f"Requested by: {command.requested_by}",
    ]
    if command.task_id:
        lines.append(f"Task: {command.task_id}")
    if command.backend:
        lines.append(f"Backend: {command.backend}")
    if resident is None:
        # Not an error: a `run_task` is honoured by the next engine to start.
        # The others will be rejected as stale, and saying so now is kinder
        # than letting the operator discover it in the command log.
        lines.append(
            "No engine is resident on this project. "
            + (
                "The next `foreman serve` will apply it."
                if command.command == "run_task"
                else (
                    "It will be rejected when an engine next starts; a starting "
                    "engine tries the agent steps anyway."
                )
                if command.command == "retry"
                else "It will be rejected when an engine next starts."
            )
        )
    else:
        lines.append(f"Resident engine: {resident.holder_id}")
    print_lines(*lines)
    return 0


def register_run(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman run` to the parser."""

    run_parser = subparsers.add_parser("run", help="Run Foreman against a project.")
    run_parser.add_argument("project_id", help="Project identifier.")
    run_parser.add_argument("--task", help="Single task identifier to run.")
    add_db_option(
        run_parser,
        help_text=f"The database containing the project workflow state. {DB_OPTION_NOTE}",
    )
    run_parser.add_argument(
        "--json-logs",
        action="store_true",
        help="Emit structured JSON-lines logs on stderr instead of staying quiet.",
    )
    set_handler(run_parser, handle_run, "run")



def register_serve(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman serve` to the parser."""

    serve_parser = subparsers.add_parser(
        "serve",
        help="Run Foreman as a resident engine for one project.",
    )
    serve_parser.add_argument("project_id", help="Project identifier.")
    serve_parser.add_argument(
        "--poll-seconds",
        type=float,
        default=DEFAULT_POLL_SECONDS,
        help=(
            "Seconds an idle engine waits before running another pass. It also "
            "wakes immediately when another process writes to the database. "
            f"Default: {DEFAULT_POLL_SECONDS}."
        ),
    )
    serve_parser.add_argument(
        "--once",
        action="store_true",
        help="Run exactly one pass and exit (cron-style deployment, and tests).",
    )
    serve_parser.add_argument(
        "--check",
        action="store_true",
        help="Say whether the engine would start (the database's layout, the project's "
        "roles and workflows), and start nothing.",
    )
    add_db_option(
        serve_parser,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    set_handler(serve_parser, handle_serve, "serve")



def register_engine(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman engine` to the parser."""

    engine_parser = subparsers.add_parser(
        "engine",
        help="Inspect and steer the resident engine for one project.",
    )
    engine_commands_parser = engine_parser.add_subparsers(
        dest="engine_command",
        metavar="engine_command",
        required=True,
    )

    engine_status = engine_commands_parser.add_parser(
        "status",
        help="Show the resident engine and its recent commands.",
    )
    engine_status.add_argument("project_id", help="Project identifier.")
    engine_status.add_argument(
        "--limit",
        type=int,
        default=10,
        help="How many recent commands to show (default: 10).",
    )
    add_db_option(
        engine_status,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    add_json_option(engine_status)
    set_handler(engine_status, handle_engine_status, "engine status")

    def _add_engine_command(
        name: str, *, command_name: str, help_text: str, needs_task: bool = False
    ) -> argparse.ArgumentParser:
        sub = engine_commands_parser.add_parser(name, help=help_text)
        sub.add_argument("project_id", help="Project identifier.")
        if needs_task:
            sub.add_argument("task_id", help="Task id or key (FOR-56).")
        sub.add_argument(
            "--by",
            default=None,
            help=(
                "Who is asking, recorded on the command. "
                "Defaults to the OS user name."
            ),
        )
        add_db_option(
            sub,
            help_text=f"The database containing the project. {DB_OPTION_NOTE}",
        )
        sub.set_defaults(engine_command_name=command_name)
        set_handler(sub, handle_engine_command, f"engine {name}")
        return sub

    # Pausing and resuming the work, and stopping a task, are holds on the
    # work now (ADR-0043): `foreman pause`, `foreman resume`.
    _add_engine_command(
        "shutdown",
        command_name="shutdown",
        help_text="Stop the running step, release the engine lock, and exit.",
    )
    retry = _add_engine_command(
        "retry",
        command_name="retry",
        help_text=(
            "Try the agent steps again now: lift the wait for a backend's "
            "usage window, once the account serves again."
        ),
    )
    retry.add_argument(
        "--backend",
        choices=BACKENDS,
        default=None,
        help="Lift only this backend's wait. Default: every backend's.",
    )
    _add_engine_command(
        "run-task",
        command_name="run_task",
        help_text="Run one task next, regardless of sprint order.",
        needs_task=True,
    )



def register_dashboard(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman dashboard` to the parser."""

    dashboard_parser = subparsers.add_parser(
        "dashboard",
        help="Start the web dashboard.",
    )
    add_db_option(
        dashboard_parser,
        help_text=f"The database for dashboard data. {DB_OPTION_NOTE}",
    )
    dashboard_parser.add_argument(
        "--host",
        default="localhost",
        help="Host to bind to (default: localhost).",
    )
    dashboard_parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to listen on (default: 8080).",
    )
    dashboard_parser.add_argument(
        "--frontend-mode",
        choices=("dist", "dev"),
        default="dist",
        help=(
            "Frontend delivery mode. Use `dist` for the shipped built React app "
            "and `dev` when a Vite dev server will serve the frontend shell."
        ),
    )
    dashboard_parser.add_argument(
        "--frontend-dev-url",
        default=DEFAULT_FRONTEND_DEV_URL,
        help=(
            "Origin for the frontend dev server when `--frontend-mode dev` is used "
            f"(default: {DEFAULT_FRONTEND_DEV_URL})."
        ),
    )
    dashboard_parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable uvicorn reload support for local dashboard backend development.",
    )
    dashboard_parser.add_argument(
        "--allowed-origin",
        dest="allowed_origins",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="Allow cross-origin browser requests from ORIGIN (repeatable). Off by default.",
    )
    dashboard_parser.add_argument(
        "--allow-remote-manager",
        dest="allow_remote_manager",
        action="store_true",
        help=(
            "Keep the manager chat enabled on a non-loopback bind. Its agent "
            "session reads the repository and runs foreman commands on this host; off by default off-loopback."
        ),
    )
    dashboard_parser.add_argument(
        "--plain-http-host",
        dest="plain_http_hosts",
        action="append",
        default=[],
        metavar="HOST",
        help=(
            "Let people sign in over plain http at HOST, the host name or IP address they open "
            "the dashboard at (repeatable, or comma-separated). Passwords and session cookies then "
            "cross the network unencrypted: only for a VPN or a trusted network. HTTPS works as "
            f"before. Default: ${PLAIN_HTTP_HOSTS_VARIABLE}, else none."
        ),
    )
    set_handler(dashboard_parser, handle_dashboard, "dashboard")

