"""Human decisions: approve, deny, and merge waivers (a person's override, ADR-0053)."""

from __future__ import annotations

import argparse
import sys

from ..engine.errors import OrchestratorError
from ..engine.orchestrator import ForemanOrchestrator
from ..mutations import MutationError
from ..domain.merge_checks import WAIVER_CHECKS
from ..store import ForemanStore, redacted_address
from .acting import acting_name, acting_person
from .remote import api_call_or_print, quote_segment, resolve_api_client
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    cli_mutations,
    print_lines,
    resolve_db_path_or_print,
    resolve_task_or_print,
    set_handler,
)


def handle_approve(args: argparse.Namespace) -> int:
    """Handle ``foreman approve``."""

    return _handle_human_gate_decision(args, outcome="approve")


def handle_deny(args: argparse.Namespace) -> int:
    """Handle ``foreman deny``."""

    return _handle_human_gate_decision(args, outcome="deny")


def handle_waive_merge(args: argparse.Namespace) -> int:
    """Handle ``foreman waive-merge``."""

    if args.waiver_type not in WAIVER_CHECKS:
        print(
            f"Invalid waiver type {args.waiver_type!r}. "
            f"Must be one of: {', '.join(sorted(WAIVER_CHECKS))}",
            file=sys.stderr,
        )
        return 1

    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(
                f"/tasks/{quote_segment(args.task_id)}/waivers",
                {
                    "waiver_type": args.waiver_type,
                    "reason": args.reason,
                    "approved_by": args.approved_by,
                },
            )
        )
        if result is None:
            return 1
        print_lines(
            "Waiver created",
            f"Server: {client.server}",
            f"Task ID: {result['task_id']}",
            f"Type: {result['waiver_type']}",
            f"Reason: {result['reason']}",
            f"Approved by: {result['actor']}",
            f"Branch: {result.get('branch')} ({str(result.get('commit') or '')[:8]})",
            f"Waiver ID: {result['id']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id, project_id=args.project_id)
        if task is None:
            return 1
        if task.project_id != args.project_id:
            print(
                f"Task {args.task_id} does not belong to project {args.project_id}",
                file=sys.stderr,
            )
            return 1

        if store.get_project(args.project_id) is None:
            print(f"Project not found: {args.project_id}", file=sys.stderr)
            return 1
        try:
            move = cli_mutations(store).waive_merge(
                task,
                waiver_type=args.waiver_type,
                reason=args.reason,
                approved_by=args.approved_by,
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    passed = (move.passed_over or ({},))[0]
    print_lines(
        "Waiver created",
        f"Database: {redacted_address(str(db_path))}",
        f"Task ID: {task.id}",
        f"Type: {args.waiver_type}",
        f"Reason: {move.reason}",
        f"Approved by: {move.actor}",
        f"Branch: {passed.get('branch')} ({str(passed.get('commit') or '')[:8]})",
        f"Waiver ID: {move.id}",
    )
    return 0


def handle_revoke_waiver(args: argparse.Namespace) -> int:
    """Handle ``foreman revoke-waiver``."""

    client = resolve_api_client(args)
    if client is not None:
        result = api_call_or_print(
            lambda: client.post(f"/waivers/{quote_segment(args.waiver_id)}/revoke", {})
        )
        if result is None:
            return 1
        print_lines(
            "Waiver revoked",
            f"Server: {client.server}",
            f"Waiver ID: {args.waiver_id}",
            f"Task ID: {result['task_id']}",
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            move = cli_mutations(store).revoke_waiver(args.waiver_id)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    print_lines(
        "Waiver revoked",
        f"Database: {redacted_address(str(db_path))}",
        f"Waiver ID: {args.waiver_id}",
        f"Task ID: {move.owner_id}",
    )
    return 0


def _handle_human_gate_decision(args: argparse.Namespace, *, outcome: str) -> int:
    client = resolve_api_client(args)
    if client is not None:
        body: dict[str, object] = {}
        if args.note is not None:
            body["note"] = args.note
        if outcome == "approve" and getattr(args, "version", None) is not None:
            body["version"] = args.version
        result = api_call_or_print(
            lambda: client.post(f"/tasks/{quote_segment(args.task_id)}/{outcome}", body)
        )
        if result is None:
            return 1
        action = "Approved" if outcome == "approve" else "Denied"
        lines = [
            f"{action} task",
            f"Server: {client.server}",
            f"Task ID: {result['task_id']}",
            f"Resume from: {result.get('paused_step')}",
            f"Next step: {result.get('next_step')}",
            f"Status: {result.get('task_status') or result['status']}",
            (
                "Engine: resident; it continues the task"
                if result.get("engine_resident")
                else (
                    "Engine: none running; continue with "
                    f"`foreman run {result.get('project_id')}` or `foreman serve {result.get('project_id')}`"
                )
            ),
        ]
        version = result.get("version") or {}
        if version.get("kind"):
            lines.append(_version_dict_line(version, bool(result.get("version_named"))))
        if args.note:
            lines.append(f"Note: {args.note}")
        if result.get("workflow_current_step"):
            lines.append(f"Persisted step: {result['workflow_current_step']}")
        if result.get("blocked_reason"):
            lines.append(f"Blocked reason: {result['blocked_reason']}")
        print_lines(*lines)
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        store.initialize()
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return 1
        orchestrator = ForemanOrchestrator(store)
        if acting_person(store) is not None:
            # Signed in, the person is held to what they may decide (ADR-0050 section 2).
            try:
                cli_mutations(store).authorize_gate_decision(task, outcome)
            except MutationError as exc:
                print(f"Failed to {outcome} task: {exc}", file=sys.stderr)
                return 1
        try:
            # A decision, not an execution: this process holds neither the
            # project's engine lock nor a task lease, so the step the decision
            # leads to is left for an engine. ADR-0011.
            result = orchestrator.resume_human_gate(
                task.id,
                outcome=outcome,
                note=args.note,
                defer=True,
                seen_version=getattr(args, "version", None),
                decided_by=acting_name(store),
            )
        except OrchestratorError as exc:
            print(f"Failed to {outcome} task: {exc}", file=sys.stderr)
            return 1
        engine_resident = store.get_engine_lock(result.task.project_id) is not None
        db_path = store.db_path

    action = "Approved" if outcome == "approve" else "Denied"
    lines = [
        f"{action} task",
        f"Database: {redacted_address(str(db_path))}",
        f"Task ID: {result.task.id}",
        f"Resume from: {result.paused_step}",
        f"Next step: {result.next_step}",
        f"Status: {result.task.status}",
        (
            "Engine: resident; it continues the task"
            if engine_resident
            else (
                "Engine: none running; continue with "
                f"`foreman run {result.task.project_id}` or `foreman serve {result.task.project_id}`"
            )
        ),
    ]
    if result.version.kind:
        lines.append(_version_line(result.version, result.version_named))
    if args.note:
        lines.append(f"Note: {args.note}")
    if result.task.workflow_current_step:
        lines.append(f"Persisted step: {result.task.workflow_current_step}")
    if result.task.blocked_reason:
        lines.append(f"Blocked reason: {result.task.blocked_reason}")
    print_lines(*lines)
    return 0


def _version_dict_line(version: dict, named: bool) -> str:
    if version.get("branch_sha"):
        base = f", default branch {str(version['base_sha'])[:7]}" if version.get("base_sha") else ""
        what = f"branch {str(version['branch_sha'])[:7]}{base}"
    elif version.get("fingerprint"):
        what = f"plan {str(version['fingerprint'])[:7]}"
        if version.get("plan_run_id"):
            what += f" of run {version['plan_run_id']}"
    else:
        what = "no version found"
    how = "the version you named" if named else "no version named; the current one"
    return f"Version: recorded against {what} ({how})"


def _version_line(version, named: bool) -> str:
    """Say which version a decision was recorded against, and whether it was named."""

    if version.branch_sha:
        base = f", default branch {version.base_sha[:7]}" if version.base_sha else ""
        what = f"branch {version.branch_sha[:7]}{base}"
    elif version.fingerprint:
        what = f"plan {version.fingerprint[:7]}"
        if version.plan_run_id:
            what += f" of run {version.plan_run_id}"
    else:
        what = "no version found"
    how = "the version you named" if named else "no version named; the current one"
    return f"Version: recorded against {what} ({how})"


def register_approve(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman approve` to the parser."""

    approve_parser = subparsers.add_parser("approve", help="Approve a paused task.")
    approve_parser.add_argument("task_id", help="Task id or key (FOR-56).")
    approve_parser.add_argument("--note", help="Optional approval note.")
    approve_parser.add_argument(
        "--version",
        help=(
            "The version you reviewed: the branch's head commit for a merge, the plan's "
            "fingerprint for a plan. The approval is refused if it has changed."
        ),
    )
    add_db_option(
        approve_parser,
        help_text=f"The database containing the paused task. {DB_OPTION_NOTE}",
    )
    set_handler(approve_parser, handle_approve, "approve")



def register_deny(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman deny` to the parser."""

    deny_parser = subparsers.add_parser("deny", help="Deny a paused task.")
    deny_parser.add_argument("task_id", help="Task id or key (FOR-56).")
    deny_parser.add_argument("--note", help="Optional denial note.")
    add_db_option(
        deny_parser,
        help_text=f"The database containing the paused task. {DB_OPTION_NOTE}",
    )
    set_handler(deny_parser, handle_deny, "deny")



def register_waive_merge(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman waive-merge` to the parser."""

    waive_parser = subparsers.add_parser(
        "waive-merge",
        help=(
            "Let a task merge past one check of the merge, at its branch's current commit: "
            "a person's override, recorded as a move of the task (see `foreman task move`)."
        ),
    )
    waive_parser.add_argument("task_id", help="Task id or key (FOR-56).")
    waive_parser.add_argument(
        "--project",
        dest="project_id",
        required=True,
        help="Project identifier.",
    )
    waive_parser.add_argument(
        "--type",
        dest="waiver_type",
        required=True,
        choices=sorted(WAIVER_CHECKS),
        help="Type of proof deficiency being waived.",
    )
    waive_parser.add_argument(
        "--reason",
        required=True,
        help="Human-readable reason for the waiver.",
    )
    waive_parser.add_argument(
        "--by",
        dest="approved_by",
        default=None,
        help="Who approved the waiver, when nobody is signed in (default: you).",
    )
    add_db_option(
        waive_parser,
        help_text=f"The database containing the task. {DB_OPTION_NOTE}",
    )
    set_handler(waive_parser, handle_waive_merge, "waive-merge")



def register_revoke_waiver(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman revoke-waiver` to the parser."""

    revoke_parser = subparsers.add_parser(
        "revoke-waiver",
        help="Revoke a merge waiver, or the checks a move passed over: the move stays on record.",
    )
    revoke_parser.add_argument(
        "waiver_id", help="The waiver's id, which is its move's id (`foreman task show --json`)."
    )
    add_db_option(
        revoke_parser,
        help_text=f"The database containing the waiver. {DB_OPTION_NOTE}",
    )
    set_handler(revoke_parser, handle_revoke_waiver, "revoke-waiver")

