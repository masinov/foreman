"""The `foreman` command: the parser and the entry point."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Sequence

from .. import __version__
from ..domain.childenv import in_agent_step
from ..domain.errors import DatabaseCopyError, ForemanError
from ..domain.on_a_copy import COPY_REFUSAL, piece_of_work
from ..domain.settings import DATABASE_ENV, DATABASE_URL_ENV
from ..store import DATABASE_ERRORS, scrub_secrets
from ..manager.proposals import manager_session
from . import (
    backlog,
    catalog,
    changelog,
    ci,
    copies,
    db,
    definitions,
    engine,
    findings,
    notes,
    gates,
    gateway,
    holds,
    manager,
    members,
    monitor,
    notify,
    outcomes,
    projects,
    proposals,
    resources,
    service,
    session,
    sprints,
    tokens,
    users,
    workers,
    worktree,
)
from .agent_step import AGENT_STEP_REFUSAL, allowed_in_agent_step
from .tasks import (
    register as tasks,
)

#: What a manager session may run (ADR-0022): commands that only read, and
#: making a proposal. Everything else changes project state, and a manager
#: changes it only by proposing. New commands are refused until listed here.
MANAGER_SESSION_COMMANDS: frozenset[str] = frozenset(
    {
        "board",
        "cost",
        "history",
        "outcomes",
        "status",
        "transcript",
        "watch",
        "projects",
        "roles",
        "workflows",
        "role list",
        "role show",
        "workflow list",
        "workflow show",
        "task show",
        "task timeline",
        "task list",
        "sprint list",
        "backlog list",
        "finding list",
        "finding show",
        "note list",
        "note show",
        "ci show",
        "worktree list",
        "notify list",
        "notify deliveries",
        "engine status",
        "token list",
        "db version",
        "proposal create",
        "proposal list",
        "proposal show",
        # What it is in charge of, and what it decided: never giving, changing
        # or ending that (ADR manager-in-charge).
        "manager show",
    }
)

MANAGER_REFUSAL = (
    "Foreman's manager cannot change project state itself. Propose the change: "
    "`foreman proposal create <project> --json <file or ->`. A person confirms it, or it is "
    "applied at once where a person has put the manager in charge and allowed it."
)

CLI_DESCRIPTION = (
    "Foreman is an autonomous development engine for spec-driven software delivery."
)


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser.

    Each command registers itself; the order here is the order of `--help`.
    """

    parser = argparse.ArgumentParser(prog="foreman", description=CLI_DESCRIPTION)
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="command")

    projects.register_init(subparsers)
    projects.register_projects(subparsers)
    projects.register_project(subparsers)
    sprints.register_sprint(subparsers)
    tasks.register_task(subparsers)
    backlog.register_backlog(subparsers)
    findings.register_finding(subparsers)
    notes.register_note(subparsers)
    ci.register_ci(subparsers)
    proposals.register_proposal(subparsers)
    manager.register_manager(subparsers)
    worktree.register_worktree(subparsers)
    tokens.register_token(subparsers)
    users.register_user(subparsers)
    members.register_member(subparsers)
    session.register_session(subparsers)
    workers.register_worker(subparsers)
    resources.register_resource(subparsers)
    gateway.register_gateway(subparsers)
    notify.register_notify(subparsers)
    engine.register_run(subparsers)
    engine.register_serve(subparsers)
    engine.register_engine(subparsers)
    holds.register_holds(subparsers)
    changelog.register_changelog(subparsers)
    copies.register_copies(subparsers)
    monitor.register_status(subparsers)
    monitor.register_board(subparsers)
    monitor.register_watch(subparsers)
    monitor.register_cost(subparsers)
    outcomes.register_outcomes(subparsers)
    monitor.register_history(subparsers)
    monitor.register_transcript(subparsers)
    gates.register_approve(subparsers)
    gates.register_deny(subparsers)
    gates.register_waive_merge(subparsers)
    gates.register_revoke_waiver(subparsers)
    catalog.register_roles(subparsers)
    catalog.register_workflows(subparsers)
    definitions.register_role(subparsers)
    definitions.register_workflow(subparsers)
    projects.register_config(subparsers)
    db.register_db(subparsers)
    engine.register_dashboard(subparsers)
    service.register_service(subparsers)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Foreman CLI."""

    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]

    if not argv:
        parser.print_help()
        return 0

    args = parser.parse_args(list(argv))
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0

    def said(exc: BaseException) -> str:
        """What an error says, without the password of any address this command was given."""

        return scrub_secrets(
            str(exc),
            [getattr(args, "db", None), os.environ.get(DATABASE_URL_ENV), os.environ.get(DATABASE_ENV)],
        )

    command_path = getattr(args, "command_path", None)
    if manager_session() is not None and command_path not in MANAGER_SESSION_COMMANDS:
        print(f"foreman {command_path}: refused. {MANAGER_REFUSAL}", file=sys.stderr)
        return 1

    if in_agent_step() and not allowed_in_agent_step(command_path, args):
        print(f"foreman {command_path}: refused. {AGENT_STEP_REFUSAL}", file=sys.stderr)
        return 1

    try:
        # One piece of work: on a copy of the database, what would change a real
        # repository is refused, and nothing of the command is kept in the copy.
        with piece_of_work(whole_process=True) as command:
            status = handler(args)
        if command.refused:
            raise DatabaseCopyError(COPY_REFUSAL)
        return status
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except ForemanError as exc:
        # Something Foreman itself refused or could not do. The message is
        # written for the operator; a traceback would only bury it.
        print(f"foreman: {said(exc)}", file=sys.stderr)
        return 1
    except DATABASE_ERRORS as exc:
        print(
            f"foreman: the database could not be used: {said(exc)}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - the last line of defence for a command
        if os.environ.get("FOREMAN_DEBUG"):
            raise
        print(
            f"foreman: unexpected error ({type(exc).__name__}): {said(exc)}\n"
            "This is a bug in Foreman. Set FOREMAN_DEBUG=1 and run again for the traceback.",
            file=sys.stderr,
        )
        return 70
