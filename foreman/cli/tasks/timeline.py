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

from ...domain.activity import ENGINE_RECORD_ROLE
from ...domain.facts import REGISTRY
from ...services import Services
from ...store import redacted_address
from ..common import print_json, print_lines, read_or_print, resolve_task_or_print
from ..remote import quote_segment


def handle_task_timeline(args: argparse.Namespace) -> int:
    """Handle ``foreman task timeline``."""

    def read(store: Any) -> dict[str, Any]:
        task = resolve_task_or_print(store, args.task_id)
        if task is None:
            return {}
        return Services(store).reports.timeline(task.id)

    timeline = read_or_print(
        args,
        read,
        api_read=lambda api: api.get(f"/tasks/{quote_segment(args.task_id)}/timeline"),
    )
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
    elif _has_run(timeline):
        # It ran: no instance was pinned for it (a task that ran before they were).
        lines.append("Workflow: none on record")
    else:
        lines.append("Workflow: not pinned (no step has started)")
    gone = timeline.get("runs_not_kept") or []
    if gone:
        lines.append(
            f"Pruned: {len(gone)} run{'s' if len(gone) != 1 else ''} no longer kept "
            "(their prompts, transcripts and events); the ledger keeps every visit."
        )
    lines.extend(_runs_apart_lines(timeline))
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
        elif kind == "decision":
            lines.extend(_decision_lines(entry))
        else:
            lines.append("Fact " + _fact_line(entry))
    return lines


def _decision_lines(decision: Mapping[str, Any]) -> list[str]:
    """What the manager decided while it was in charge, why, and for whom."""

    return [
        f"Decision {decision['at']}, by {decision['actor']} on behalf of {decision['on_behalf_of']}",
        f"  {decision['what']}",
        f"  Why: {decision['why']}",
        f"  Mandate: {decision['mandate_id']} (proposal {decision['proposal_id']})",
    ]


def _short(sha: Any) -> str:
    return str(sha)[:10] if sha else "-"


def _visit_lines(visit: Mapping[str, Any]) -> list[str]:
    number = f", visit {visit['visit']}" if visit.get("visit") is not None else ""
    ended = visit.get("ended_at") or ("still at the step" if visit.get("open") else "not on record")
    started = visit.get("started_at") or "not on record"
    if visit.get("start_read_from") == "ledger":
        # Its earliest record is in the ledger; a run it names that is gone is said so.
        gone = [run for run in visit.get("runs") or [] if run.get("id") and not (run.get("kept") or {}).get("run")]
        started += " (its first record in the ledger" + ("; its run is not kept)" if gone else ")")
    lines = [f"{visit['step']}{number}: {started} -> {ended}"]
    if visit.get("shares_number"):
        lines.append(
            f"  Numbered before migration 70: another visit of {visit['step']} has this number too "
            "(then a visit's number was the cap's count); read apart by its records"
        )
    lines.append(f"  From {_short(visit.get('started_from'))} | about {_short(visit.get('subject'))}")
    given = visit.get("given")
    if given is not None:
        lines.append("  Given: " + _given_words(given, first=visit.get("visit") == 1))
    for run in visit.get("runs") or []:
        lines.extend(_run_lines(run))
    lines.append("  Engine established:" + ("" if visit["engine"] else " nothing"))
    for fact in visit["engine"]:
        lines.append("    " + _fact_line(fact))
        if fact.get("name") == "merge.guard":
            lines.extend(_merge_guard_lines(fact))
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
        lines.extend(_rested_on_lines(move, indent="    "))
        lines.extend(_move_detail(move, indent="    "))
    return lines


def _merge_guard_lines(fact: Mapping[str, Any]) -> list[str]:
    """Show each requirement of a ``merge.guard`` fact with how and at what level it was met."""

    guard = fact.get("guard")
    if not isinstance(guard, Mapping):
        return []
    lines: list[str] = []
    for label, key in (("Met by engine", "met_by_engine"), ("Met by said", "met_by_said")):
        for item in guard.get(key) or []:
            if not isinstance(item, Mapping):
                continue
            level = item.get("level") or "-"
            actor = f" by {item['actor']}" if item.get("actor") else ""
            ref = (
                f", fact {item['fact_id']}"
                if item.get("fact_id")
                else f", move {item['transition_id']}"
                if item.get("transition_id")
                else f", {item['source']}"
                if item.get("source")
                else ""
            )
            lines.append(f"      {label}: {item.get('name')} [{level}{actor}{ref}]")
    for item in guard.get("passed_over") or []:
        if not isinstance(item, Mapping):
            continue
        who = item.get("passed_over_by") or "override"
        check = f", check {item['check']}" if item.get("check") else ""
        move = f", move {item['transition_id']}" if item.get("transition_id") else ""
        lines.append(f"      Passed over: {item.get('name')} (by {who}{check}{move})")
    for item in guard.get("unmet") or []:
        if not isinstance(item, Mapping):
            continue
        req_lvl = item.get("required_level") or "-"
        why = f": {item['reason']}" if item.get("reason") else ""
        lines.append(f"      Unmet: {item.get('name')} [requires {req_lvl}]{why}")
    for item in guard.get("not_applicable") or []:
        if not isinstance(item, Mapping):
            continue
        why = f" ({item['reason']})" if item.get("reason") else ""
        lines.append(f"      Not applicable: {item.get('name')}{why}")
    return lines


def _run_lines(run: Mapping[str, Any]) -> list[str]:
    """One run of a visit: who ran it, when, what it was given and sent after, and what is no longer kept."""

    who = f" ({run['role_id']})" if run.get("role_id") else ""
    when = f", started {run['started_at']}" if run.get("started_at") else ""
    lines = [f"  Run {run.get('id') or '(no run named)'}{who}{when}"]
    for given in run.get("given") or []:
        value = given.get("value") if isinstance(given.get("value"), Mapping) else {}
        lines.append("    Given: " + _prompt_words(value, files=True))
        fallback = value.get("fallback")
        if isinstance(fallback, Mapping):
            lines.append("    Fallback: " + _prompt_words(fallback))
    for sent in run.get("sent") or []:
        lines.append("    Sent: " + _sent_words(sent.get("value")))
    for added in run.get("added") or []:
        lines.append(f"    Added, said by {added['actor']}: " + _added_words(added.get("value")))
    kept = run.get("kept") or {}
    if run.get("id") and kept and not kept.get("run"):
        lost = ", ".join(["its record", *(["prompt"] if kept.get("prompt") is False else []), "transcript and events"])
        lines.append(f"    No longer kept: pruned ({lost})")
    elif kept:
        lost = [name for name in ("prompt", "events") if kept.get(name) is False]
        if lost:
            lines.append(f"    No longer kept: its {' and '.join(lost)}")
    return lines


def _prompt_words(value: Mapping[str, Any], *, files: bool = False) -> str:
    """A prompt as ``task show`` printed it: its digest and size, files, and its parts of any size."""

    text = f"prompt {str(value.get('digest'))[:12]} ({value.get('size')} bytes)"
    text += " resumes its session;" if value.get("resumes_session") else ";"
    if files:
        count = len(value.get("files") or [])
        text += f" {count} file{'s' if count != 1 else ''};"
    parts = ", ".join(str(part.get("name")) for part in value.get("parts") or [] if part.get("size"))
    return text + f" parts: {parts or 'none'}"


def _sent_words(value: Any) -> str:
    """What each attempt of a run was sent after the hand-over (``step.sent``)."""

    attempts = value.get("attempts") if isinstance(value, Mapping) else None
    shown = [
        f"{attempt.get('attempt')}: {attempt.get('sends')} {str(attempt.get('digest'))[:12]}"
        + (f" ({attempt.get('size')} bytes)" if attempt.get("size") is not None else "")
        for attempt in attempts or []
        if isinstance(attempt, Mapping)
    ]
    return "attempts " + ("; ".join(shown) or "none")


def _added_words(value: Any) -> str:
    """What a worker says it added to an attempt's text (``step.added``)."""

    if not isinstance(value, Mapping):
        return _value_words("step.added", value)
    names = ", ".join(str(part.get("name")) for part in value.get("added") or [] if isinstance(part, Mapping))
    return (
        f"attempt {value.get('attempt')}: {names or 'nothing'}; "
        f"text {str(value.get('digest'))[:12]} ({value.get('size')} bytes)"
    )


def _given_words(given: Mapping[str, Any], *, first: bool) -> str:
    """A visit's hand-over by its parts, against the step's last whole hand-over before it.

    A part of size 0 was given nothing and is not listed. One compared with
    nothing is the step's first only when it is the step's visit 1; a later
    visit's has no earlier hand-over on record.
    """

    names = []
    for part in given.get("parts") or []:
        if not part.get("size"):
            continue
        change = part.get("change")
        names.append(f"{part['name']} ({change})" if change and change != "same" else str(part["name"]))
    text = ", ".join(names) or "no parts"
    if given.get("removed"):
        text += f"; not given now: {', '.join(given['removed'])}"
    compared = given.get("compared_with_visit")
    if compared is not None:
        text += f" [against visit {compared}, run {given.get('compared_with_run')}]"
    elif first:
        text += " [the step's first hand-over]"
    else:
        text += " [no earlier hand-over of the step on record]"
    if given.get("read_from") == "fallback":
        text += " (read from its fallback: the run resumes its session)"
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


def _rested_on_lines(move: Mapping[str, Any], *, indent: str) -> list[str]:
    """The records a move out names as what its outcome was read from; that it names none, when it does not."""

    named = move.get("rested_on")
    if named is None:
        return [f"{indent}Rested on: it names no fact (written before moves named them)"]
    if not named:
        return [f"{indent}Rested on: it names no fact"]
    lines = [f"{indent}Rested on:"]
    for item in named:
        if not item.get("on_record"):
            lines.append(f"{indent}  {item['kind']} {item['id']}: not on record")
            continue
        commit = (item.get("subject") or {}).get("commit")
        at = f", {item['step']}" if item.get("step") else ""
        at += f" visit {item['visit']}" if at and item.get("visit") is not None else ""
        lines.append(
            f"{indent}  {item['name']} [{item['level']}{' by ' + item['actor'] if item.get('actor') else ''}]"
            f" about {'commit ' + _short(commit) if commit else 'no commit'}{at} ({item['id']})"
        )
    return lines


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
        changes = conditions.get("changes") or {}
        if changes.get("head"):
            lines.append(f"{indent}Read at commit {_short(changes['head'])}")
        passed = conditions.get("passed_over_step")
        if passed:
            why = "; ".join(_condition(item) for item in passed["why"]) or "-"
            lines.append(f"{indent}Passed over: {passed['step'] or '(the end)'} (the default route), because {why}")
        else:
            lines.append(f"{indent}Default route: {conditions.get('default_step') or '(the end)'}")
        for route in conditions.get("not_taken") or []:
            why = "; ".join(_condition(item) for item in route["why"])
            lines.append(f"{indent}Passed over: {route['step'] or '(the end)'}, because its route did not hold: {why}")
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
        + f": {_value_words(fact['name'], fact['value'])}"
    )


#: The longest a fact's value is printed, and the longest one field of it.
VALUE_LIMIT = 240
FIELD_LIMIT = 100
#: The mark a value cut short carries: what was left out, and where it is whole.
CUT_MARK = "[cut: {what}; --json has it whole]"


def _value_words(name: str, value: Any) -> str:
    """A fact's value on one line, so that what it records is not cut away.

    The fields its registry entry names first (``domain/facts.py``: what it
    must hold, then what it may), then the rest by name, each ``field=value``.
    The fields it must hold are always printed, each cut to
    :data:`FIELD_LIMIT` with ``...``; the others while the line is shorter
    than :data:`VALUE_LIMIT`, and those left out are named in a mark
    (:data:`CUT_MARK`). A list of objects is printed the same way, item by
    item.
    """

    entry = REGISTRY.get(name)
    shape = entry.shape if entry is not None else None
    if isinstance(value, Mapping):
        return _object_words(value, shape)
    if isinstance(value, (list, tuple)):
        items = [
            "{" + _object_words(item, shape, limit=FIELD_LIMIT * 2) + "}"
            if isinstance(item, Mapping)
            else _cut(_json(item))
            for item in value
        ]
        text, left = "", 0
        for number, item in enumerate(items):
            if text and len(text) + len(item) + 2 > VALUE_LIMIT:
                left = len(items) - number
                break
            text = f"{text}, {item}" if text else item
        text = f"{len(items)} item{'s' if len(items) != 1 else ''}: {text or '-'}"
        if left:
            text += " " + CUT_MARK.format(what=f"{left} more item{'s' if left != 1 else ''}")
        return text
    return _cut(_json(value), VALUE_LIMIT)


def _object_words(value: Mapping[str, Any], shape: Any, *, limit: int = VALUE_LIMIT) -> str:
    required = [key for key in (shape.fields if shape is not None else ()) if key in value]
    optional = [key for key in (shape.optional if shape is not None else ()) if key in value and key not in required]
    rest = sorted(key for key in value if key not in required and key not in optional)
    text = ", ".join(f"{key}={_cut(_json(value[key]))}" for key in required)
    left: list[str] = []
    for key in [*optional, *rest]:
        piece = f"{key}={_cut(_json(value[key]))}"
        if text and len(text) + len(piece) + 2 > limit:
            left.append(key)
            continue
        text = f"{text}, {piece}" if text else piece
    if left:
        text += " " + CUT_MARK.format(what=", ".join(left))
    return text or "{}"


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _cut(text: str, limit: int = FIELD_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _has_run(timeline: Mapping[str, Any]) -> bool:
    """Whether the record shows that the task started.

    Its filing and Foreman's own records about it (a document it rests on
    changed, say) are not steps: with only those it has not started, as the
    dashboard's Timeline tab reads it (``timelineWords.js`` ``runsApart``).
    """

    return bool(timeline["entries"]) or any(
        run.get("as") != "filing" and run.get("role_id") != ENGINE_RECORD_ROLE
        for run in timeline.get("runs_apart") or []
    )


def _runs_apart_lines(timeline: Mapping[str, Any]) -> list[str]:
    """The runs of no visit, each with what it is: the filing, a run before the ledger, a run of no visit."""

    task = timeline["task"]
    runs: list[Mapping[str, Any]] = timeline.get("runs_apart") or []
    key = task.get("task_key") or task["id"]
    lines: list[str] = []
    for run in runs:
        if run.get("as") == "filing":
            role = f" by {run['role_id']}" if run.get("role_id") else ""
            lines.append(f"Filed: {run.get('started_at') or '-'}{role} (run {run['id']})")
    before = [run for run in runs if run.get("as") == "before_ledger"]
    other = [run for run in runs if run.get("as") == "of_no_visit"]
    started = _has_run(timeline)
    if not started:
        lines.append("Not started: nothing in the ledger yet." if runs else "Nothing on record yet.")
        if not before and not other:
            return lines
    if before:
        # When it started is all the record says of such a run, not why the ledger does not name it.
        many = len(before) != 1
        count = f"{len(before)} run{'s' if many else ''}"
        if timeline["entries"]:
            lines.append(
                f"Before the ledger: {count} of this task started before its first record, "
                f"and the ledger does not name {'them' if many else 'it'}:"
            )
        elif started:
            lines.append(f"No move or fact of this task is on record; {count} of it {'are' if many else 'is'}:")
        else:
            lines.append(f"Foreman made {len(before)} record{'s' if many else ''} about this task:")
        lines.extend(_run_brief(run) for run in before)
    if other:
        lines.append(f"Of no visit: {len(other)} run{'s' if len(other) != 1 else ''} no visit's record names:")
        for run in other:
            named = f"; named by {', '.join(run['named_by'])}" if run.get("named_by") else ""
            lines.append(_run_brief(run) + named)
    if before or other:
        lines.append(f"  Their records: foreman task show {key}; one run's record and events: foreman transcript <run>")
    return lines


def _run_brief(run: Mapping[str, Any]) -> str:
    role = f" ({run['role_id']})" if run.get("role_id") else ""
    if not (run.get("kept") or {}).get("run", True):
        return f"  {run['id']} (pruned: its record is not kept)"
    return (
        f"  {run['id']} {run.get('step') or '(no step)'}{role} {run.get('status') or '-'}, "
        f"started {run.get('started_at') or '-'}"
    )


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
