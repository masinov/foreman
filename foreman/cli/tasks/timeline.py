"""``foreman task timeline``: a task's visits, moves and facts, the engine's beside the agent's (FOR-276).

The structure is ``ReportService.timeline`` (``domain/timeline.py``); with
``--json`` it is printed as it is, the same as ``GET
/api/v1/tasks/<id>/timeline`` returns.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from typing import Any

from ...services import Services
from ...store import redacted_address
from ..common import print_json, print_lines, read_or_print, resolve_task_or_print


def handle_task_timeline(args: argparse.Namespace) -> int:
    """Handle ``foreman task timeline``."""

    def read(store: Any) -> dict[str, Any]:
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return {}
        return Services(store).reports.timeline(task.id)

    timeline = read_or_print(args, read)
    if not timeline:
        return 1
    if args.as_json:
        print_json(timeline)
        return 0
    print_lines(*describe_timeline(timeline))
    return 0


def describe_timeline(timeline: Mapping[str, Any]) -> list[str]:
    """The timeline as lines a person reads, oldest first."""

    task = timeline["task"]
    lines = [
        "Timeline",
        f"Database: {redacted_address(str(timeline['database']))}",
        f"Task: {task.get('task_key') or task['id']} | {task['title']} | status={task['status']}",
    ]
    instance = timeline.get("instance")
    if instance:
        lines.append(
            f"Workflow: {instance['workflow_id']} (digest {str(instance['digest'])[:12]}, "
            f"since {instance['started_at']}"
            + (f", ended {instance['ended_at']}" if instance.get("ended_at") else "")
            + ")"
        )
    else:
        lines.append("Workflow: not pinned (no step has started)")
    gone = timeline.get("runs_not_kept") or []
    if gone:
        lines.append(
            f"Pruned: {len(gone)} run{'s' if len(gone) != 1 else ''} no longer kept "
            "(their prompts, transcripts and events); the ledger keeps every visit."
        )
    if not timeline["entries"]:
        lines.append("Nothing on record yet.")
    for entry in timeline["entries"]:
        lines.append("")
        kind = entry["kind"]
        if kind == "visit":
            lines.extend(_visit_lines(entry))
        elif kind == "block":
            lines.extend(_block_lines(entry))
        elif kind == "move":
            lines.append("Move " + _move_line(entry))
            lines.extend(_move_detail(entry, indent="  "))
        else:
            lines.append("Fact " + _fact_line(entry))
    return lines


def _short(sha: Any) -> str:
    return str(sha)[:10] if sha else "-"


def _visit_lines(visit: Mapping[str, Any]) -> list[str]:
    number = f", visit {visit['visit']}" if visit.get("visit") is not None else ""
    ended = visit.get("ended_at") or ("still at the step" if visit.get("open") else "not on record")
    lines = [
        f"{visit['step']}{number}: {visit.get('started_at') or 'not on record'} -> {ended}",
        f"  Run: {', '.join(visit['runs']) or 'none'} | from {_short(visit.get('started_from'))} "
        f"| about {_short(visit.get('subject'))}",
    ]
    given = visit.get("given")
    if given is not None:
        lines.append("  Given: " + _given_words(given))
    lines.append("  Engine established:" + ("" if visit["engine"] else " nothing"))
    for fact in visit["engine"]:
        lines.append("    " + _fact_line(fact))
    lines.append("  Said:" + ("" if visit["said"] else " nothing"))
    for fact in visit["said"]:
        lines.append("    " + _fact_line(fact))
        for check in fact.get("checks") or []:
            saw = check.get("engine_saw")
            seen = (
                f"the engine saw exit {saw.get('exit_code')}"
                if saw and saw.get("exit_code") is not None
                else "the engine saw no exit" if saw else "the engine did not see it run"
            )
            lines.append(
                f"      `{check['command']}` said {check.get('said') or '-'}; {seen}: {check['check']}"
            )
    for move in visit.get("moves") or []:
        lines.append("  At the step: " + _move_line(move))
        lines.extend(_move_detail(move, indent="    "))
    move = visit.get("move_out")
    if move is not None:
        lines.append("  Move out: " + _move_line(move))
        lines.extend(_move_detail(move, indent="    "))
    gone = [run_id for run_id, kept in (visit.get("kept") or {}).items() if not kept["run"]]
    lost = [
        f"{run_id} ({', '.join(name for name in ('prompt', 'events') if not kept[name])})"
        for run_id, kept in (visit.get("kept") or {}).items()
        if kept["run"] and not (kept["prompt"] and kept["events"])
    ]
    if gone:
        lines.append(f"  No longer kept: run {', '.join(gone)} (pruned: its prompt, transcript and events)")
    if lost:
        lines.append(f"  No longer kept of run {'; '.join(lost)}")
    return lines


def _given_words(given: Mapping[str, Any]) -> str:
    compared = given.get("compared_with_visit")
    names = []
    for part in given.get("parts") or []:
        change = part.get("change")
        names.append(f"{part['name']} ({change})" if change and change != "same" else str(part["name"]))
    text = ", ".join(names) or "no parts"
    if given.get("removed"):
        text += f"; not given now: {', '.join(given['removed'])}"
    text += (
        f" [compared with visit {compared}]"
        if compared is not None
        else " [first visit given anything]"
    )
    files = len(given.get("files") or [])
    if files:
        text += f"; {files} file{'s' if files != 1 else ''}"
    if given.get("resumes_session"):
        text += "; resumes its session"
    return text


def _who(move: Mapping[str, Any]) -> str:
    return move["made_by"] + (f" ({move['actor']})" if move.get("actor") else "")


def _move_line(move: Mapping[str, Any]) -> str:
    line = (
        f"{move.get('from_step') or '(no step)'} -> {move.get('to_step') or '(no step)'} "
        f"on {move['outcome']}, by {_who(move)} at {move['at']}"
    )
    # A person's reason; one that is only the action's name says nothing more.
    if move.get("made_by") != "step" and move.get("reason") and move["reason"] != move["outcome"]:
        line += f": {move['reason']}"
    return line


def _move_detail(move: Mapping[str, Any], *, indent: str) -> list[str]:
    lines = []
    conditions = move.get("conditions")
    if conditions:
        held = "; ".join(_condition(item) for item in conditions["held"]) or "none (the default route)"
        lines.append(f"{indent}Conditions that held: {held}")
        if conditions.get("not_held"):
            lines.append(
                f"{indent}Did not hold: " + "; ".join(_condition(item) for item in conditions["not_held"])
            )
        passed = conditions.get("passed_over_step")
        if passed:
            why = "; ".join(_condition(item) for item in passed["why"]) or "-"
            lines.append(f"{indent}Passed over: {passed['step'] or '(the end)'} (the default route), because {why}")
        else:
            lines.append(f"{indent}Default route: {conditions.get('default_step') or '(the end)'}")
    led_to = move.get("led_to")
    if led_to:
        lines.append(
            f"{indent}The outcome had led: {led_to.get('outcome')} to {led_to.get('step') or '(no step)'}"
        )
    for check in move.get("passed_over") or []:
        name = check.get("check")
        at = f" at {_short(check.get('commit'))}" if check.get("commit") else ""
        lines.append(f"{indent}Check passed over: {name}{at}" + (" (revoked)" if move.get("revoked") else ""))
    return lines


def _condition(item: Mapping[str, Any]) -> str:
    return f"{item['condition']} = {json.dumps(item.get('value'), default=str)}"


def _fact_line(fact: Mapping[str, Any]) -> str:
    about = ", ".join(f"{kind} {str(value)[:12]}" for kind, value in (fact.get("subject") or {}).items())
    return (
        f"{fact['name']} [{fact['level']} by {fact['actor']}]"
        + (f" about {about}" if about else "")
        + f": {_value_words(fact['value'])}"
    )


def _value_words(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= 160 else text[:157] + "..."


def _block_lines(block: Mapping[str, Any]) -> list[str]:
    started = block.get("started")
    if started is None:
        lines = [f"Block {block.get('block_kind')} (its start is not on record)"]
    else:
        where = f" at {started['step']}" if started.get("step") else ""
        lines = [
            f"Block {block.get('block_kind')}, scope {block.get('scope') or '-'}{where}: "
            f"{started['at']}, by {started['actor']} ({started['level']})"
        ]
        if started.get("reason"):
            lines.append(f"  Reason: {started['reason']}")
        if started.get("resume_at"):
            lines.append(f"  Resumes at: {started['resume_at']}")
    ended = block.get("ended")
    if ended is None:
        lines.append("  Not ended")
    else:
        how = f", {ended['how']}" if ended.get("how") else ""
        lines.append(
            f"  Ended: {ended['at']}, by {ended['actor']} ({ended['level']}){how}; status {ended.get('status')}"
        )
    return lines
