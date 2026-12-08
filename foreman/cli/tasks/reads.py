"""``foreman task show`` and ``foreman task list``.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from ...domain.findings import STATE_WORDS
from ...domain.rests_on import DocumentRef
from ...services import Services
from ...services.errors import NotFoundError
from ...store import ForemanStore, redacted_address
from ..common import (
    read_or_print,
    BLOCKED_KIND_HINTS,
    describe_block,
    format_step_visits,
    format_usd,
    print_json,
    print_lines,
    render_event_line,
    resolve_db_path_or_print,
    resolve_task_or_print,
    truncate_text,
)


def describe_filed_from(created_by: str | None, filed_from: dict | None) -> str | None:
    """"Filed by the developer while working on FOR-12", or None for other tasks."""

    if not filed_from:
        return None
    role = (created_by or "").removeprefix("agent:")
    who = f"the {role.replace('_', ' ').replace('-', ' ')}" if role else "an agent"
    if not filed_from["exists"]:
        return f"Filed by {who} while working on a task that no longer exists"
    return f"Filed by {who} while working on {filed_from['task_key'] or filed_from['task_id']}"


def describe_dependencies(dependencies: list[dict]) -> str:
    """"Waits for: FOR-1 (done), FOR-2 (todo)", or "Waits for: nothing".

    A todo task starts only once each task it waits for is done; a task it
    waits for that was deleted is shown as such, since it never will be.
    """

    if not dependencies:
        return "Waits for: nothing"
    named = [
        f"{dep['task_key'] or dep['id']} ({dep['status']})"
        if dep["status"] is not None
        else f"{dep['id']} (deleted)"
        for dep in dependencies
    ]
    return "Waits for: " + ", ".join(named)


def describe_workflow_line(workflow: dict) -> str:
    """The workflow a task runs through, what chose it, its digest, and whether its source has changed since."""

    name = workflow["workflow_id"] or "none"
    digest = (workflow["digest"] or "")[:12] or "unknown"
    chosen = workflow.get("chosen") or "nothing chooses one"
    if not workflow["pinned"]:
        return (
            f"Workflow: {name} (digest {digest}; {chosen}; chosen and pinned when its first "
            "step starts)"
        )
    since = f"since {workflow['started_at']}"
    source = "the project's" if workflow.get("chosen_by") == "project" else f"workflow {name}"
    if workflow["changed_since"] is None:
        return f"Workflow: {name} (digest {digest}, {chosen}, kept {since}; {source} cannot be read now)"
    if not workflow["changed_since"]:
        return f"Workflow: {name} (digest {digest}, {chosen}, kept {since}; {source} is the same now)"
    now = workflow["now_workflow_id"] or "none"
    now_digest = (workflow["now_digest"] or "")[:12] or "unknown"
    return (
        f"Workflow: {name} (digest {digest}, {chosen}, kept {since}; {source} has changed "
        f"since: {now}, digest {now_digest})"
    )


def describe_finish(finished: dict | None) -> str | None:
    """How a done task finished, in one line; None for a task that is not done or finished otherwise."""

    if not finished:
        return None
    how, at, sha = finished["how"], finished.get("at"), (finished.get("sha") or "")[:10]
    if how == "merged":
        return f"Finished: merged{f' as {sha}' if sha else ''} at {at}"
    if how == "merged_by_hand":
        return f"Finished: merged by hand by {finished.get('by') or 'a person'}{f' as {sha}' if sha else ''} at {at}"
    if how == "ended_without_merge":
        return (
            f"Finished: ended without a merge at {at}: its workflow has no merge step, nothing was "
            f"merged, and its branch is kept{f' at {sha}' if sha else ''}"
        )
    if how == "closed_by_hand":
        return f"Finished: closed by hand by {finished.get('by') or 'a person'} at {at}, without a merge"
    return None


def describe_transitions(transitions: list[dict[str, Any]]) -> list[str]:
    """The task's moves, one line each, oldest first (ADR-0053 decision 2)."""

    if not transitions:
        return []
    lines = ["Moves:"]
    for move in transitions:
        by = move["made_by"] + (f" ({move['actor']})" if move.get("actor") else "")
        line = (
            f"  {move['at']} {move.get('from_step') or '(no step)'} -> "
            f"{move.get('to_step') or '(no step)'} on {move['outcome']}, by {by}"
        )
        if move.get("made_by") == "override" and move.get("reason"):
            line += f": {move['reason']}"
        lines.append(line)
    return lines


def describe_facts(groups: list[dict[str, Any]]) -> list[str]:
    """The task's facts by step and visit, one line each (ADR-0053 decision 3)."""

    if not groups:
        return []
    lines = ["Facts:"]
    for group in groups:
        visit = f" (visit {group['visit']})" if group.get("visit") else ""
        lines.append(f"  {group.get('step') or '(no step)'}{visit}:")
        for fact in group["facts"]:
            about = ", ".join(f"{kind} {str(value)[:12]}" for kind, value in fact["subject"].items())
            lines.append(
                f"    {fact['name']} [{fact['level']} by {fact['actor']}]"
                + (f" about {about}" if about else "")
                + f": {_fact_words(fact['value'], fact['name'])}"
            )
    return lines


def _fact_words(value: Any, name: str | None = None) -> str:
    """A fact's value on one line, cut to fit."""

    if name == "step.given" and isinstance(value, dict):
        # What a step was given: its parts by name, the files, the prompt's digest.
        parts = ", ".join(str(part.get("name")) for part in value.get("parts") or [] if part.get("size"))
        files = len(value.get("files") or [])
        text = f"prompt {str(value.get('digest'))[:12]} ({value.get('size')} bytes)"
        text += " resumes its session;" if value.get("resumes_session") else ";"
        text += f" {files} file{'s' if files != 1 else ''}; parts: {parts}"
        return text if len(text) <= 240 else text[:237] + "..."
    if name == "step.sent" and isinstance(value, dict):
        # What each attempt was sent, and what was added to it after the hand-over.
        attempts = []
        for attempt in value.get("attempts") or []:
            added = ", ".join(f"{part.get('name')} by {part.get('by')}" for part in attempt.get("added") or [])
            attempts.append(
                f"{attempt.get('attempt')}: {attempt.get('sends')} {str(attempt.get('digest'))[:12]}"
                + (f" + {added}" if added else "")
            )
        text = "attempts " + "; ".join(attempts)
        return text if len(text) <= 240 else text[:237] + "..."
    text = json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= 160 else text[:157] + "..."


def handle_task_show(args: argparse.Namespace) -> int:
    """Handle ``foreman task show``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        task_row = resolve_task_or_print(store, args.task_id)
        if task_row is None:
            return 1
        try:
            history = Services(store).reports.history(task_row.id)
        except NotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.as_json:
        print_json(history)
        return 0

    task, totals, runs, events = history["task"], history["totals"], history["runs"], history["events"]
    latest_run = runs[-1] if runs else None
    active_run = next((run for run in reversed(runs) if run["status"] == "running"), None)
    latest_event = events[-1] if events else None
    kind = task["blocked_kind"]

    lines = [
        "Task",
        f"Database: {redacted_address(str(history['database']))}",
        f"Task: {task['id']} | {task['title']}",
        f"Project: {history['project']['id']} | {history['project']['name'] or 'unknown'}",
        f"Sprint: {history['sprint']['id']} | {history['sprint']['title'] or 'unknown'}",
        f"Status: {task['status']} | type={task['task_type']} | created_by={task['created_by']}",
        "Responsible: "
        + (task["responsible"]["login"] if task.get("responsible") else "nobody (the owners)"),
        (
            f"Totals: runs={totals['run_count']} | "
            f"tokens={totals['total_token_count']} | "
            f"cost_usd={format_usd(float(totals['total_cost_usd']))} | "
            f"duration_ms={totals['total_duration_ms']}"
        ),
        f"Step visits: {format_step_visits(task['step_visit_counts'])}",
    ]
    if history["findings"]:
        lines.append(
            "Findings: "
            + ", ".join(
                f"{finding['finding_key']} ({finding['severity']}, "
                f"{STATE_WORDS[finding['state']]})"
                for finding in history["findings"]
            )
        )
    lines.append(describe_dependencies(task["dependencies"]))
    filed_from_line = describe_filed_from(task["created_by"], history["filed_from"])
    if filed_from_line:
        lines.append(filed_from_line)
    if task["branch_name"]:
        lines.append(f"Branch: {task['branch_name']}")
    if task["worktree_path"]:
        lines.append(f"Worktree: {task['worktree_path']}")
    if task["assigned_role"]:
        lines.append(f"Assigned role: {task['assigned_role']}")
    lines.append(describe_workflow_line(task["workflow"]))
    finish_line = describe_finish(task.get("finished"))
    if finish_line:
        lines.append(finish_line)
    if task["workflow_current_step"]:
        lines.append(f"Current step: {task['workflow_current_step']}")
    lines.extend(describe_transitions(history.get("transitions") or []))
    lines.extend(describe_facts(history.get("facts") or []))
    resource_wait = task.get("waits_for_resources")
    if resource_wait:
        lines.append(
            f"Waits for resources (step {resource_wait['step']}, since "
            f"{resource_wait['asked_at']}): {resource_wait['words']}"
        )
    if task["executor_overrides"]:
        lines.append(
            f"Executor overrides: {json.dumps(task['executor_overrides'], sort_keys=True)}"
        )
    if kind is not None:
        lines.append(f"Blocked kind: {kind} ({BLOCKED_KIND_HINTS[kind]})")
    block = task.get("block")
    if block:
        lines.append(describe_block(block))
    if task["blocked_reason"]:
        lines.append(f"Blocked reason: {task['blocked_reason']}")
    asked = task.get("question")
    if asked:
        lines.append(f"Question (asked at {asked['step']}): {asked['question']}")
        recommended = asked["recommendation"]["option"]
        for number, option in enumerate(asked["options"], start=1):
            mark = "  <- recommended" if number == recommended else ""
            lines.append(f"  {number}. {option}{mark}")
        lines.append(f"Recommended because: {asked['recommendation']['why']}")
        lines.append("Answer with: foreman task answer <task> --option <n> | --text <words>")

    if active_run is not None:
        lines.append(
            "Active run: "
            f"{active_run['id']} | role={active_run['role_id']} | step={active_run['workflow_step']} | "
            f"status={active_run['status']} | started_at={active_run['started_at'] or 'unknown'}"
        )
    else:
        lines.append("Active run: none")

    if latest_run is not None:
        latest_parts = [
            latest_run["id"],
            f"role={latest_run['role_id']}",
            f"step={latest_run['workflow_step']}",
            f"status={latest_run['status']}",
            f"cost_usd={format_usd(latest_run['cost_usd'])}",
            f"tokens={latest_run['token_count']}",
            f"duration_ms={latest_run['duration_ms'] or 0}",
        ]
        if latest_run["outcome"]:
            latest_parts.append(f"outcome={latest_run['outcome']}")
        if latest_run["outcome_detail"]:
            latest_parts.append(f"detail={truncate_text(latest_run['outcome_detail'])}")
        lines.append(f"Latest run: {' | '.join(latest_parts)}")
    else:
        lines.append("Latest run: none")

    if latest_event is not None:
        lines.append(
            "Latest event: "
            + render_event_line(
                latest_event["event_type"],
                latest_event["timestamp"],
                latest_event["role_id"],
                latest_event["payload"],
            )
        )
    else:
        lines.append("Latest event: none")

    lines.append("Recent runs:")
    recent_runs = runs[-max(args.runs, 0):] if args.runs > 0 else []
    if not recent_runs:
        lines.append("- none")
    for run in recent_runs:
        parts = [
            run["id"],
            f"role={run['role_id']}",
            f"step={run['workflow_step']}",
            f"status={run['status']}",
        ]
        if run.get("role_digest"):
            parts.append(f"role_digest={run['role_digest'][:12]}")
        if run["outcome"]:
            parts.append(f"outcome={run['outcome']}")
        if run["outcome_detail"]:
            parts.append(f"detail={truncate_text(run['outcome_detail'])}")
        lines.append(f"- {' | '.join(parts)}")

    lines.append("Recent events:")
    recent_events = events[-max(args.events, 0):] if args.events > 0 else []
    if not recent_events:
        lines.append("- none")
    for event in recent_events:
        lines.append(
            f"- {render_event_line(event['event_type'], event['timestamp'], event['role_id'], event['payload'])}"
        )

    print_lines(*lines)
    return 0

def handle_task_list(args: argparse.Namespace) -> int:
    """Handle ``foreman task list``."""

    listing = read_or_print(
        args,
        lambda store: Services(store).reports.tasks(
            args.project_id,
            sprint_id=getattr(args, "sprint", None),
            rests_on=getattr(args, "rests_on", None),
        ),
    )
    if listing is None:
        return 1
    if getattr(args, "as_json", False):
        print_json(
            {key: value for key, value in listing.items() if key not in ("project_name", "sprints")}
        )
        return 0

    lines = [
        "Tasks",
        f"Database: {redacted_address(str(listing['database']))}",
        f"Project: {listing['project_id']} | {listing['project_name']}",
    ]
    if not listing["tasks"]:
        lines.append(
            f"No task rests on {args.rests_on}."
            if getattr(args, "rests_on", None)
            else "No tasks are defined for this project."
        )
    for sprint in listing["sprints"]:
        sprint_tasks = [task for task in listing["tasks"] if task["sprint_id"] == sprint["id"]]
        if not sprint_tasks:
            continue
        lines.append(
            f"Backlog: {sprint['id']}"
            if sprint.get("kind") == "backlog"
            else f"Sprint: {sprint['id']} | {sprint['title']} | status={sprint['status']}"
        )
        for task in sprint_tasks:
            lines.append(
                f"- {task['id']} | {task['task_type']} | {task['title']} | status={task['status']} | "
                f"runs={task['runs']} | "
                f"tokens={task['tokens']} | "
                f"cost_usd={format_usd(task['cost_usd'])}"
            )
            for ref in task["rests_on"] if getattr(args, "rests_on", None) else ():
                lines.append(
                    f"    rests on {DocumentRef(ref['path'], ref['heading']).label()}"
                    f" (named at {ref['commit'][:10]})"
                )

    print_lines(*lines)
    return 0
