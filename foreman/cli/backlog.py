"""The backlog: list, add, accept, decline, plan, unplan (ADR-0021)."""

from __future__ import annotations

import argparse
import sys

from ..domain.models import BACKLOG_STATES, TASK_TYPES
from ..mutations import MutationError
from ..services.backlog import BACKLOG_PAGE_LIMIT, BacklogQueryError, read_backlog
from ..store import ForemanStore, redacted_address
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    add_responsible_options,
    cli_mutations,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    resolve_task_or_print,
    responsible_from_args,
    set_handler,
    truncate_text,
)
from .remote import api_call_or_print, quote_segment, resolve_api_client
from .tasks.changes import label_lines
from .tasks.lifecycle import handle_task_accept

#: Section headings, in the order the list shows them (the design's words).
_SECTIONS: tuple[tuple[str, str], ...] = (
    ("filed", "Filed, not accepted"),
    ("accepted", "Accepted, not planned"),
    ("declined", "Declined"),
)


#: How many of the keys of work closed by hand the list names.
_CLOSED_SHOWN = 10


def _split_states(values: list[str]) -> list[str]:
    return [piece for value in values for piece in (p.strip() for p in value.split(",")) if piece]


def handle_backlog_list(args: argparse.Namespace) -> int:
    """Handle ``foreman backlog list``."""

    client = resolve_api_client(args)
    if client is not None:
        params: dict[str, object] = {"limit": args.limit, "offset": args.offset}
        states = _split_states(args.status)
        if states:
            params["status"] = states
        if args.query:
            params["q"] = args.query
        page = api_call_or_print(
            lambda: client.get(f"/projects/{quote_segment(args.project_id)}/backlog", params)
        )
        if page is None:
            return 1
        project_id = page.get("project_id", args.project_id)
        project_name = page.get("project_name") or project_id
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            project = resolve_project_or_print(store, args.project_id)
            if project is None:
                return 1
            try:
                page = read_backlog(
                    store,
                    project,
                    states=_split_states(args.status),
                    query=args.query,
                    limit=args.limit,
                    offset=args.offset,
                )
            except BacklogQueryError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            project_id, project_name = project.id, project.name

    if args.as_json:
        print_json(page)
        return 0

    who = "a user" if page["triage"] == "human" else "Foreman"
    lines = [
        f"Backlog: {project_id} | {project_name}",
        f"Filed work is accepted by {who}. "
        f"Filed {page['counts']['filed']}, accepted {page['counts']['accepted']}, "
        f"declined {page['counts']['declined']}.",
    ]
    closed = page["closed_by_hand"]
    if closed:
        # Work built by hand and closed with `task done --merged` was never
        # planned: it is in no sprint, and this is where a person finds it.
        shown = ", ".join(closed[-_CLOSED_SHOWN:])
        lines.append(
            f"Closed by hand, never planned: {len(closed)} "
            f"({'the last ' + str(_CLOSED_SHOWN) + ': ' if len(closed) > _CLOSED_SHOWN else ''}{shown}; "
            "`foreman task show <key>`)."
        )
    if not page["tasks"]:
        lines.append("Nothing matches." if page["total"] else "The backlog is empty.")
    for state, heading in _SECTIONS:
        entries = [task for task in page["tasks"] if task["state"] == state]
        if not entries:
            continue
        lines.append(f"{heading} ({page['counts'][state]})")
        for task in entries:
            fixes = ", ".join(finding["finding_key"] for finding in task["findings"])
            lines.append(
                f"  {task['task_key'] or task['id']} | {task['task_type']} | "
                f"{truncate_text(task['title'])} | filed by {task['created_by']} | {task['id']}"
                + (f" | fixes {fixes}" if fixes else "")
            )
    shown = len(page["tasks"])
    if page["total"] > args.offset + shown:
        lines.append(
            f"Showing {args.offset + 1}-{args.offset + shown} of {page['total']}; "
            f"use --offset {args.offset + shown} for more."
        )
    print_lines(*lines)
    return 0


def handle_backlog_add(args: argparse.Namespace) -> int:
    """Handle ``foreman backlog add``."""

    client = resolve_api_client(args)
    if client is not None:
        body: dict[str, object] = {
            "title": args.title,
            "task_type": args.task_type,
            "description": args.description,
            "acceptance_criteria": args.criteria,
            "rests_on": args.rests_on,
            "labels": args.label,
            "workflow": args.workflow,
            "priority": args.priority,
            "accept": args.accept,
        }
        if getattr(args, "no_responsible", False):
            body["responsible"] = None
        elif getattr(args, "responsible", None):
            body["responsible"] = args.responsible
        filed = api_call_or_print(
            lambda: client.post(f"/projects/{quote_segment(args.project_id)}/backlog", body)
        )
        if filed is None:
            return 1
        state = "accepted, not planned" if filed.get("status") == "todo" else "filed, not accepted"
        labels = filed.get("labels") or []
        triage = filed.get("triage") or {}
        triage_line = (
            f"Triage: {triage.get('value')} ({triage.get('source')})"
            if isinstance(triage, dict) and triage.get("value")
            else f"Triage: {triage}"
        )
        print_lines(
            "Filed task into the backlog",
            f"Server: {client.server}",
            f"Project: {args.project_id}",
            f"Task: {filed['id']} | {filed.get('task_key')} | {filed['title']}",
            f"Type: {filed['task_type']}",
            *([f"Labels: {', '.join(labels)}"] if labels else []),
            *(
                [f"Workflow: {filed['named_workflow']} (named by the task)"]
                if filed.get("named_workflow")
                else []
            ),
            f"State: {state}",
            triage_line,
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
        mutations = cli_mutations(store)
        try:
            filed = mutations.file_task(
                project,
                title=args.title,
                task_type=args.task_type,
                description=args.description,
                acceptance_criteria=args.criteria,
                rests_on=args.rests_on,
                labels=args.label,
                workflow=args.workflow,
                priority=args.priority,
                created_by=mutations.actor or "human",
                responsible=responsible_from_args(store, args),
                accept=args.accept,
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    task = filed.task
    state = "accepted, not planned" if task.status == "todo" else "filed, not accepted"
    print_lines(
        "Filed task into the backlog",
        f"Database: {redacted_address(str(db_path))}",
        f"Project: {project.id} | {project.name}",
        f"Task: {task.id} | {task.task_key} | {task.title}",
        f"Type: {task.task_type}",
        *label_lines(task),
        *([f"Workflow: {task.named_workflow} (named by the task)"] if task.named_workflow else []),
        f"State: {state}",
        f"Triage: {filed.triage.value} ({filed.triage.source})",
    )
    return 0


def handle_backlog_decline(args: argparse.Namespace) -> int:
    """Handle ``foreman backlog decline``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/decline", {"reason": args.reason}
            )
        )
        if task is None:
            return 1
        print_lines(
            "Declined task",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
            "It stays in the backlog, marked declined. "
            "`foreman backlog list --status declined` shows it.",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        try:
            cli_mutations(store).decline_task(task, args.reason)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Declined task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        "It stays in the backlog, marked declined. "
        "`foreman backlog list --status declined` shows it.",
    )
    return 0


def handle_backlog_plan(args: argparse.Namespace) -> int:
    """Handle ``foreman backlog plan``."""

    if bool(args.sprint_id) == bool(args.new_sprint):
        print("Name a sprint with --sprint, or a new one with --new-sprint.", file=sys.stderr)
        return 1
    client = resolve_api_client(args)
    if client is not None:
        body: dict[str, object] = {"task_ids": list(args.task_ids)}
        if args.sprint_id:
            body["sprint_id"] = args.sprint_id
        else:
            body["new_sprint"] = {"title": args.new_sprint, "goal": args.goal}
        planned = api_call_or_print(
            lambda: client.post(f"/projects/{quote_segment(args.project_id)}/backlog/plan", body)
        )
        if planned is None:
            return 1
        sprint = planned["sprint"]
        task_ids = planned.get("task_ids") or []
        created = " (new)" if planned.get("created_sprint") else ""
        print_lines(
            f"Planned {len(task_ids)} task(s)",
            f"Server: {client.server}",
            f"Sprint: {sprint['id']} | {sprint['title']}{created} | status={sprint['status']}",
            *(f"Task: {task_id}" for task_id in task_ids),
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
        tasks = []
        for task_id in args.task_ids:
            task = resolve_task_or_print(store, task_id, project_id=project.id)
            if task is None:
                return 1
            if task.project_id != project.id:
                print(f"Task {task_id} does not belong to project {project.id}.", file=sys.stderr)
                return 1
            tasks.append(task)
        sprint = None
        if args.sprint_id:
            sprint = store.get_sprint(args.sprint_id)
            if sprint is None or sprint.is_backlog:
                print(f"Unknown sprint: {args.sprint_id}", file=sys.stderr)
                return 1
        try:
            planned = cli_mutations(store).plan_tasks(
                tasks,
                sprint=sprint,
                new_sprint_title=args.new_sprint,
                new_sprint_goal=args.goal,
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    created = " (new)" if planned.created_sprint else ""
    print_lines(
        f"Planned {len(planned.tasks)} task(s)",
        f"Database: {redacted_address(str(db_path))}",
        f"Sprint: {planned.sprint.id} | {planned.sprint.title}{created} | "
        f"status={planned.sprint.status}",
        *(f"Task: {task.id} | {task.title}" for task in planned.tasks),
    )
    return 0


def handle_backlog_unplan(args: argparse.Namespace) -> int:
    """Handle ``foreman backlog unplan``."""

    client = resolve_api_client(args)
    if client is not None:
        task = api_call_or_print(
            lambda: client.post(f"/tasks/{quote_segment(args.task_id)}/unplan", {})
        )
        if task is None:
            return 1
        print_lines(
            "Moved task back to the backlog",
            f"Server: {client.server}",
            f"Task: {task['id']} | {task['title']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        from_sprint = task.sprint_id
        try:
            cli_mutations(store).unplan_task(task)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        db_path = store.db_path

    print_lines(
        "Moved task back to the backlog",
        f"Database: {redacted_address(str(db_path))}",
        f"Task: {task.id} | {task.title}",
        f"From sprint: {from_sprint}",
    )
    return 0


def register_backlog(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman backlog` to the parser."""

    backlog_parser = subparsers.add_parser(
        "backlog",
        help="Work that is filed or accepted and not yet planned into a sprint.",
    )
    commands = backlog_parser.add_subparsers(
        dest="backlog_command", metavar="backlog_command", required=True
    )
    project_db_help = f"The database containing the project. {DB_OPTION_NOTE}"
    task_db_help = f"The database containing the task. {DB_OPTION_NOTE}"

    backlog_list = commands.add_parser(
        "list", help="List the backlog: filed work first, then accepted work."
    )
    backlog_list.add_argument("project_id", help="Project identifier.")
    backlog_list.add_argument(
        "--status",
        action="append",
        default=[],
        metavar="STATE",
        help=(
            f"Only these states ({', '.join(BACKLOG_STATES)}); repeatable or "
            "comma-separated. Defaults to filed and accepted."
        ),
    )
    backlog_list.add_argument("--query", "-q", help="Match part of the title, key or id.")
    backlog_list.add_argument(
        "--limit", type=int, default=BACKLOG_PAGE_LIMIT, help="How many to show."
    )
    backlog_list.add_argument("--offset", type=int, default=0, help="How many to skip.")
    add_json_option(backlog_list)
    add_db_option(backlog_list, help_text=project_db_help)
    set_handler(backlog_list, handle_backlog_list, "backlog list")

    backlog_add = commands.add_parser(
        "add", help="File a task into the backlog. The triage policy decides if it is accepted."
    )
    backlog_add.add_argument("project_id", help="Project identifier.")
    backlog_add.add_argument("--title", required=True, help="Task title.")
    backlog_add.add_argument(
        "--type", dest="task_type", default="feature", choices=TASK_TYPES, help="Task type."
    )
    backlog_add.add_argument("--criteria", help="Acceptance criteria.")
    backlog_add.add_argument("--description", help="Task description.")
    backlog_add.add_argument(
        "--rests-on",
        action="append",
        metavar="PATH[#HEADING]",
        help="A document of the repository the task rests on, optionally with a "
        "heading: `docs/specs/engine-design-v3.md#6.3`. It must exist on the default "
        "branch; Foreman records that branch's commit with it. Repeat for several.",
    )
    backlog_add.add_argument(
        "--label",
        action="append",
        metavar="NAME",
        help="A label the project names (its `labels` setting) for the task to carry. "
        "Repeat for several.",
    )
    backlog_add.add_argument(
        "--workflow",
        metavar="WORKFLOW",
        help="The workflow the task is to run through: one the project can use. Without it, "
        "the first of the project's `workflow_rules` that matches the task chooses, else the "
        "project's workflow, when its first step starts.",
    )
    backlog_add.add_argument(
        "--priority",
        type=int,
        default=0,
        help="Priority; 0 is the default. A higher number goes first, in the backlog and once "
        "planned into a sprint.",
    )
    backlog_add.add_argument(
        "--accept",
        action="store_true",
        help="File it already accepted: you are the one deciding.",
    )
    add_responsible_options(backlog_add)
    add_db_option(backlog_add, help_text=project_db_help)
    set_handler(backlog_add, handle_backlog_add, "backlog add")

    backlog_accept = commands.add_parser(
        "accept", help="Accept a filed task. It stays in the backlog until planned."
    )
    backlog_accept.add_argument("task_id", help="Task id or key (FOR-56).")
    add_db_option(backlog_accept, help_text=task_db_help)
    set_handler(backlog_accept, handle_task_accept, "backlog accept")

    backlog_decline = commands.add_parser(
        "decline", help="Decline a filed task. It is kept, marked declined."
    )
    backlog_decline.add_argument("task_id", help="Task id or key (FOR-56).")
    backlog_decline.add_argument("--reason", help="Why it was declined.")
    add_db_option(backlog_decline, help_text=task_db_help)
    set_handler(backlog_decline, handle_backlog_decline, "backlog decline")

    backlog_plan = commands.add_parser(
        "plan", help="Plan accepted tasks into a planned or active sprint, or a new one."
    )
    backlog_plan.add_argument("project_id", help="Project identifier.")
    backlog_plan.add_argument("task_ids", nargs="+", metavar="TASK", help="Tasks to plan, by id or key.")
    target = backlog_plan.add_mutually_exclusive_group(required=True)
    target.add_argument("--sprint", dest="sprint_id", help="An existing planned or active sprint.")
    target.add_argument(
        "--new-sprint", dest="new_sprint", metavar="TITLE", help="Create a planned sprint."
    )
    backlog_plan.add_argument("--goal", help="Goal of the new sprint.")
    add_db_option(backlog_plan, help_text=project_db_help)
    set_handler(backlog_plan, handle_backlog_plan, "backlog plan")

    backlog_unplan = commands.add_parser(
        "unplan", help="Move a task that has not started from its sprint back to the backlog."
    )
    backlog_unplan.add_argument("task_id", help="Task id or key (FOR-56).")
    add_db_option(backlog_unplan, help_text=task_db_help)
    set_handler(backlog_unplan, handle_backlog_unplan, "backlog unplan")
