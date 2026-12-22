"""Sprints: add, activate, list, complete."""

from __future__ import annotations

import argparse
import sys

from ..definitions.sprint_workflow import sprint_workflow_shown
from ..mutations import MutationError
from ..services import Services
from ..store import ForemanStore, redacted_address
from .common import (
    read_or_print,
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    cli_mutations,
    format_run_totals,
    format_task_counts,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    resolve_sprint_or_print,
    set_handler,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client


def handle_sprint_add(args: argparse.Namespace) -> int:
    """Handle ``foreman sprint add``."""

    client = resolve_api_client(args)
    if client is not None:
        body: dict[str, object] = {"title": args.title, "goal": args.goal}
        if args.workflow is not None:
            body["workflow"] = args.workflow
        sprint = api_call_or_print(
            lambda: client.post(f"/projects/{quote_segment(args.project_id)}/sprints", body)
        )
        if sprint is None:
            return 1
        print_lines(
            "Created sprint",
            f"Server: {client.server}",
            f"Project: {sprint.get('project_id', args.project_id)}",
            f"Sprint: {sprint['id']} | {sprint['title']}",
            f"Goal: {sprint.get('goal') or 'n/a'}",
            f"Status: {sprint['status']}",
            f"Order: {sprint['order_index']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1

        try:
            sprint = cli_mutations(store).create_sprint(
                project, title=args.title, goal=args.goal, workflow=args.workflow
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Created sprint",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {project.id} | {project.name}",
        f"Sprint: {sprint.id} | {sprint.title}",
        f"Goal: {sprint.goal or 'n/a'}",
        f"Status: {sprint.status}",
        f"Order: {sprint.order_index}",
    )
    return 0


def handle_sprint_activate(args: argparse.Namespace) -> int:
    """Handle ``foreman sprint activate``."""

    client = resolve_api_client(args)
    if client is not None:
        sprint = api_call_or_print(
            lambda: client.patch(f"/sprints/{quote_segment(args.sprint_id)}", {"status": "active"})
        )
        if sprint is None:
            return 1
        print_lines(
            "Activated sprint",
            f"Server: {client.server}",
            f"Project: {sprint.get('project_id', '')}",
            f"Sprint: {sprint['id']} | {sprint['title']}",
            f"Status: {sprint['status']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        sprint = resolve_sprint_or_print(store, args.sprint_id)
        if sprint is None:
            return 1
        try:
            cli_mutations(store).transition_sprint(sprint, "active")
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path
        project = store.get_project(sprint.project_id)

    print_lines(
        "Activated sprint",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {sprint.project_id} | {project.name if project is not None else 'unknown'}",
        f"Sprint: {sprint.id} | {sprint.title}",
        f"Status: {sprint.status}",
    )
    return 0


def format_sprint_workflow(shown: dict | None) -> str:
    """``workflow=sprint_default (the project's) | step=tasks``: the workflow a sprint runs through and its step."""

    if not shown or not shown.get("workflow_id"):
        return "workflow=none"
    how = shown.get("how_chosen")
    line = f"workflow={shown['workflow_id']}" + (f" ({how})" if how else "")
    if not shown.get("pinned"):
        return f"{line} | step=none: pinned when it is activated"
    return f"{line} | step={shown.get('step') or 'none: ended'}"


def handle_sprint_list(args: argparse.Namespace) -> int:
    """Handle ``foreman sprint list``."""

    listing = read_or_print(
        args,
        lambda store: Services(store).reports.sprints(args.project_id),
        api_read=lambda api: api.get(f"/projects/{quote_segment(args.project_id)}/sprints/report"),
    )
    if listing is None:
        return 1
    if getattr(args, "as_json", False):
        print_json({key: value for key, value in listing.items() if key != "project_name"})
        return 0

    lines = [
        "Sprints",
        f"Database: {redacted_address(str(listing['database']))}",
        f"Project: {listing['project_id']} | {listing['project_name']}",
    ]
    if not listing["sprints"]:
        lines.append("No sprints are defined for this project.")
    for sprint in listing["sprints"]:
        lines.append(
            f"{sprint['id']} | status={sprint['status']} | order={sprint['order_index']} | title={sprint['title']}"
        )
        lines.append(
            f"goal={sprint['goal'] or 'n/a'} | {format_task_counts(sprint['task_counts'])} | "
            f"{format_run_totals(sprint['run_totals'])}"
        )
        lines.append(format_sprint_workflow(sprint.get("workflow")))

    print_lines(*lines)
    return 0

def handle_sprint_complete(args: argparse.Namespace) -> int:
    """Handle ``foreman sprint complete``."""

    client = resolve_api_client(args)
    if client is not None:
        body: dict[str, object] = {"status": "completed"}
        if args.pass_over:
            body["pass_over"] = list(args.pass_over)
        if args.note is not None:
            body["note"] = args.note
        sprint = api_call_or_print(
            lambda: client.patch(f"/sprints/{quote_segment(args.sprint_id)}", body)
        )
        if sprint is None:
            return 1
        checkpoint = sprint.get("checkpoint")
        lines = [
            "Completed sprint",
            f"Server: {client.server}",
            f"Project: {sprint.get('project_id', '')}",
            f"Sprint: {sprint['id']} | {sprint['title']}",
            f"Status: {sprint['status']}",
            f"Completed at: {sprint.get('completed_at')}",
        ]
        if checkpoint and checkpoint.get("problem"):
            lines.append(f"Not tagged: {checkpoint['problem']}")
        elif checkpoint:
            lines.append(f"Tagged: {checkpoint['tag']} at {str(checkpoint['sha'] or '')[:7]}")
            if checkpoint.get("note_path"):
                lines.append(f"Note: {checkpoint['note_path']}")
            if checkpoint.get("changelog_path"):
                lines.append(f"Changelog: {checkpoint['changelog_path']}")
        print_lines(*lines)
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        sprint = resolve_sprint_or_print(store, args.sprint_id)
        if sprint is None:
            return 1
        try:
            cli_mutations(store).transition_sprint(
                sprint, "completed", pass_over=tuple(args.pass_over or ()), note=args.note
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        project = store.get_project(sprint.project_id)
        db_path = store.db_path
        checkpoint = Services(store).sprints.get_sprint(sprint.id).get("checkpoint")

    lines = [
        "Completed sprint",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {sprint.project_id} | {project.name if project is not None else 'unknown'}",
        f"Sprint: {sprint.id} | {sprint.title}",
        f"Status: {sprint.status}",
        f"Completed at: {sprint.completed_at}",
    ]
    if checkpoint and checkpoint.get("problem"):
        lines.append(f"Not tagged: {checkpoint['problem']}")
    elif checkpoint:
        lines.append(f"Tagged: {checkpoint['tag']} at {str(checkpoint['sha'] or '')[:7]}")
        if checkpoint.get("note_path"):
            lines.append(f"Note: {checkpoint['note_path']}")
        if checkpoint.get("changelog_path"):
            lines.append(f"Changelog: {checkpoint['changelog_path']}")
    print_lines(*lines)
    return 0


def handle_sprint_send_back(args: argparse.Namespace) -> int:
    """Handle ``foreman sprint send-back``: a person's ``deny`` at the gate the sprint waits at."""

    client = resolve_api_client(args)
    if client is not None:
        body = {"note": args.note} if args.note is not None else {}
        sprint = api_call_or_print(
            lambda: client.post(f"/sprints/{quote_segment(args.sprint_id)}/send-back", body)
        )
        if sprint is None:
            return 1
        print_lines(
            "Sent the sprint back",
            f"Sprint: {sprint['id']} | {sprint['title']}",
            format_sprint_workflow(sprint.get("workflow")),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        sprint = resolve_sprint_or_print(store, args.sprint_id)
        if sprint is None:
            return 1
        try:
            cli_mutations(store).send_back_sprint(sprint, note=args.note)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        shown = sprint_workflow_shown(store, sprint)
    print_lines(
        "Sent the sprint back",
        f"Sprint: {sprint.id} | {sprint.title}",
        format_sprint_workflow(shown),
    )
    return 0


def register_sprint(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman sprint` to the parser."""

    sprint_parser = subparsers.add_parser(
        "sprint",
        help="Manage sprints.",
    )
    sprint_commands = sprint_parser.add_subparsers(
        dest="sprint_command",
        metavar="sprint_command",
        required=True,
    )
    sprint_add = sprint_commands.add_parser("add", help="Create a sprint.")
    sprint_add.add_argument("project_id", help="Project identifier.")
    sprint_add.add_argument("--title", required=True, help="Sprint title.")
    sprint_add.add_argument("--goal", required=True, help="Sprint goal.")
    sprint_add.add_argument(
        "--workflow",
        help="The workflow the sprint runs through, if not the project's sprint_workflow "
        "(a sprint's workflow: a tasks step and a close). Pinned when the sprint is activated.",
    )
    add_db_option(
        sprint_add,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    set_handler(sprint_add, handle_sprint_add, "sprint add")

    sprint_activate = sprint_commands.add_parser(
        "activate",
        help="Activate a sprint.",
    )
    sprint_activate.add_argument("sprint_id", help="Sprint identifier.")
    add_db_option(
        sprint_activate,
        help_text=f"The database containing the sprint. {DB_OPTION_NOTE}",
    )
    set_handler(sprint_activate, handle_sprint_activate, "sprint activate")

    sprint_list = sprint_commands.add_parser("list", help="List project sprints.")
    sprint_list.add_argument("project_id", help="Project identifier.")
    add_db_option(
        sprint_list,
        help_text=f"The database containing the project. {DB_OPTION_NOTE}",
    )
    add_json_option(sprint_list)
    set_handler(sprint_list, handle_sprint_list, "sprint list")

    sprint_complete = sprint_commands.add_parser(
        "complete",
        help="Complete a sprint.",
    )
    sprint_complete.add_argument("sprint_id", help="Sprint identifier.")
    sprint_complete.add_argument(
        "--pass-over",
        action="append",
        metavar="STEP",
        help="A check of the sprint (a command or test step of its workflow) whose last result "
        "is a failure, passed over by this decision: recorded as an override that names it. "
        "Repeat it for each failing check. Without it a sprint with a failing check is not finished.",
    )
    sprint_complete.add_argument("--note", help="Why: recorded with the decision.")
    add_db_option(
        sprint_complete,
        help_text=f"The database containing the sprint. {DB_OPTION_NOTE}",
    )
    set_handler(sprint_complete, handle_sprint_complete, "sprint complete")

    sprint_send_back = sprint_commands.add_parser(
        "send-back",
        help="Send an active sprint back from the gate it waits at, to its tasks (the gate's deny).",
    )
    sprint_send_back.add_argument("sprint_id", help="Sprint identifier.")
    sprint_send_back.add_argument("--note", help="Why: recorded with the decision.")
    add_db_option(
        sprint_send_back,
        help_text=f"The database containing the sprint. {DB_OPTION_NOTE}",
    )
    set_handler(sprint_send_back, handle_sprint_send_back, "sprint send-back")

