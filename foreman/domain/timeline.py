"""A task's timeline: its visits, moves and facts, the engine's beside the agent's (ADR-0053, FOR-276).

The ledger (``transitions``, ``facts``) and the task's workflow instance are
read into one structure, :func:`build_timeline`, that ``foreman task
timeline`` prints and ``GET /api/v1/tasks/<id>/timeline`` returns (and
``--json`` prints, the same). Nothing else is read for it but whether a run's
detail is still kept: pruning removes runs, their events and their prompts,
never the ledger, so a pruned task still has every visit, and the detail no
longer kept is marked.

The timeline is a list of **entries** in the order they happened, each of
one kind:

- ``visit``: one visit of a step, keyed by the step and the visit's number
  (``tasks.step_visit_numbers``). Its run(s), when it started (the move that
  brought the task to the step, else its first record) and ended (its move
  out), the commit it started from and the one it is about; what it was
  given (``step.given``: the parts by name, each compared with the previous
  visit of the same step that was given something); its facts in two
  groups, what the engine established (``engine_ran``, ``engine_saw``) and
  what was said (``agent_said``, ``person_said``), each with its actor, a
  review's claims about its tests shown with what the review check saw of
  them; the moves made while the task stayed at the step (a merge waiver);
  and its move out, with who made it, the conditions that held and, for a
  route a condition chose over the default, the default's step passed over
  and why; and the checks a person passed over.
- ``block``: a block and its end (``block.started``, ``block.ended``), with
  the kind, the scope and who.
- ``move``: a move out of no visit: the start of the workflow, an unblock
  from no step, a waiver given before the step was recorded, a move made
  from a step no visit of which had started, or after its visit had ended.
- ``fact``: a fact of no visit (a merge recorded by hand).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .facts import AGENT_SAID, ENGINE_RAN, ENGINE_SAW, PERSON_SAID, WORKER_SAID, Fact
from .given import STEP_GIVEN, STEP_SENT
from .transitions import STEP, Transition, commit_of

#: The levels of what the engine established, and of what was said.
ENGINE_LEVELS: tuple[str, ...] = (ENGINE_RAN, ENGINE_SAW)
SAID_LEVELS: tuple[str, ...] = (WORKER_SAID, AGENT_SAID, PERSON_SAID)

#: A block's facts: shown between visits, not as a visit's facts.
BLOCK_STARTED = "block.started"
BLOCK_ENDED = "block.ended"

#: The kinds of entry.
VISIT = "visit"
BLOCK = "block"
MOVE = "move"
FACT = "fact"

#: What the review check made of a test the review says it ran (``review.tests``),
#: from what the engine saw of it (``review.command``, ``engine/verdict.py``).
CONFIRMED = "confirmed"  # said passed; the engine saw it exit 0
CONTRADICTED = "contradicted"  # said passed; the engine saw it fail
NO_EXIT = "no_exit_recorded"  # the engine saw it run, with no exit status to read
NOT_SEEN = "not_seen"  # the engine did not see the review run it
NOT_COMPARED = "not_compared"  # said failed or could not run: the check compares a pass only


@dataclass(frozen=True, slots=True)
class RunKept:
    """What is still kept of one run: its record, its prompt, its events."""

    run: bool
    prompt: bool = False
    events: bool = False

    def as_dict(self) -> dict[str, bool]:
        return {"run": self.run, "prompt": self.prompt, "events": self.events}


GONE = RunKept(run=False)


def _when(text: str | None) -> datetime:
    """A recorded time, for ordering; one that cannot be read sorts first."""

    if not text:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _ends_visit(move: Transition) -> bool:
    """Whether ``move`` leaves the visit it is made from.

    A move to another step does; so does the step's own outcome sending it to
    the same step again (a route back to itself, a retry with another model).
    A person's move that leaves the task where it is (a merge waiver) does not.
    """

    return move.to_step != move.from_step or move.made_by == STEP


def _conditions(move: Transition) -> dict[str, Any] | None:
    """The conditions a route a condition chose read, and the step passed over (ADR-0053 decision 2)."""

    if move.facts is None:
        return None
    facts = move.facts
    values = facts.get("values") or {}
    held = [{"condition": text, "value": values.get(text)} for text in facts.get("held") or []]
    not_held = [
        {"condition": text, "value": values.get(text)} for text in facts.get("not_held") or []
    ]
    conditions: dict[str, Any] = {
        "trigger": facts.get("trigger"),
        "default_taken": bool(facts.get("default")),
        "held": held,
        "not_held": not_held,
        "default_step": move.default_step,
        "passed_over_step": None,
    }
    if facts.get("changes") is not None:
        conditions["changes"] = facts.get("changes")
    if not facts.get("default") and move.default_step != move.to_step:
        # The route the conditions chose went elsewhere than the default: the
        # default's step was passed over, and the conditions that held are why.
        conditions["passed_over_step"] = {"step": move.default_step, "why": held}
    return conditions


def _move(move: Transition, revoked: frozenset[str]) -> dict[str, Any]:
    """One move as the timeline shows it."""

    shown: dict[str, Any] = {
        "id": move.id,
        "seq": move.seq,
        "at": move.at,
        "from_step": move.from_step,
        "to_step": move.to_step,
        "outcome": move.outcome,
        "made_by": move.made_by,
        "actor": move.actor,
        "reason": move.reason,
        "subject": move.subject,
        "run_id": move.run_id,
        "visit": move.visit,
        "conditions": _conditions(move),
        "led_to": dict(move.led_to) if move.led_to is not None else None,
        "passed_over": [dict(entry) for entry in move.passed_over or ()],
    }
    if move.passed_over:
        # A person may withdraw what an override passed over; the move stays.
        shown["revoked"] = move.id in revoked
    return shown


def _fact(fact: Fact) -> dict[str, Any]:
    return {
        "id": fact.id,
        "seq": fact.seq,
        "at": fact.at,
        "name": fact.name,
        "level": fact.level,
        "actor": fact.actor,
        "run_id": fact.run_id,
        "subject": fact.subject.as_dict(),
        "value": fact.value,
    }


def _test_checks(said: Fact, seen: Sequence[Fact]) -> list[dict[str, Any]]:
    """Each test a review says it ran, beside what the review check saw of it."""

    confirmed = {
        str(entry.get("command") or ""): entry
        for fact in seen
        if fact.run_id == said.run_id or not said.run_id
        for entry in [fact.value]
        if isinstance(entry, Mapping) and entry.get("cited_as") == "tests"
    }
    checks: list[dict[str, Any]] = []
    for entry in said.value if isinstance(said.value, list) else []:
        if not isinstance(entry, Mapping):
            continue
        command = str(entry.get("command") or "")
        result = entry.get("result")
        saw = confirmed.get(command)
        if saw is None:
            check = NOT_SEEN
        elif saw.get("failed") is None:
            check = NO_EXIT
        elif result != "passed":
            check = NOT_COMPARED
        else:
            check = CONTRADICTED if saw.get("failed") else CONFIRMED
        checks.append(
            {
                "command": command,
                "said": result,
                "engine_saw": (
                    {key: saw.get(key) for key in ("exit_code", "failed", "ran") if key in saw}
                    if saw is not None
                    else None
                ),
                "check": check,
            }
        )
    return checks


def _parts_compared(
    parts: Sequence[Mapping[str, Any]], before: Sequence[Mapping[str, Any]] | None
) -> tuple[list[dict[str, Any]], list[str]]:
    """``parts`` each with how it compares with ``before`` (by name, in order), and the names gone."""

    if before is None:
        return [{**dict(part), "change": None} for part in parts], []
    earlier: dict[str, list[str]] = {}
    for part in before:
        earlier.setdefault(str(part.get("name")), []).append(str(part.get("digest")))
    compared: list[dict[str, Any]] = []
    for part in parts:
        name = str(part.get("name"))
        digests = earlier.get(name)
        if not digests:
            change = "added"
        else:
            change = "same" if digests.pop(0) == part.get("digest") else "changed"
        compared.append({**dict(part), "change": change})
    removed = [name for name, left in earlier.items() for _ in left]
    return compared, removed


@dataclass(slots=True)
class _Visit:
    step: str
    number: int
    facts: list[Fact]
    moves: list[Transition]
    out: Transition | None = None


def build_timeline(
    *,
    task: Mapping[str, Any],
    instance: Mapping[str, Any] | None,
    transitions: Sequence[Transition],
    facts: Sequence[Fact],
    revoked: Iterable[str] = (),
    kept: Mapping[str, RunKept] | None = None,
) -> dict[str, Any]:
    """The timeline of one task, from its ledger and its instance (see the module).

    ``task`` is what names the task (``id``, ``task_key``, ``title``,
    ``status``, ``workflow_current_step``, ``open_visit``: the step and the
    number of the visit the task is at, or None). ``kept`` says, by run id,
    what is still kept of each run the ledger names; a run not in it is gone.
    """

    revoked_ids = frozenset(revoked)
    kept = kept or {}
    visits: dict[tuple[str, int], _Visit] = {}
    order: list[tuple[str, int]] = []

    def visit_of(step: str, number: int) -> _Visit:
        key = (step, number)
        if key not in visits:
            visits[key] = _Visit(step=step, number=number, facts=[], moves=[])
            order.append(key)
        return visits[key]

    entries: list[tuple[datetime, int, dict[str, Any]]] = []
    loose_moves: list[Transition] = []
    for move in transitions:
        if move.from_step is None or move.visit is None:
            # From no step, or from a step no visit of which had started.
            loose_moves.append(move)
            continue
        visit = visit_of(move.from_step, move.visit)
        if visit.out is not None:
            # Made from the step after its visit had ended (before the next began).
            loose_moves.append(move)
        elif _ends_visit(move):
            visit.out = move
        else:
            visit.moves.append(move)

    block_facts: list[Fact] = []
    for fact in facts:
        if fact.name in (BLOCK_STARTED, BLOCK_ENDED):
            block_facts.append(fact)
        elif fact.step is None or fact.visit is None:
            entries.append((_when(fact.at), 2, {"kind": FACT, **_fact(fact)}))
        else:
            visit_of(fact.step, fact.visit).facts.append(fact)

    open_visit = task.get("open_visit")
    arrivals = [move for move in transitions if move.to_step is not None]
    given_before: dict[str, tuple[int | None, list[Mapping[str, Any]]]] = {}
    shown_visits: list[dict[str, Any]] = []
    for key in sorted(order, key=lambda key: _visit_sort_key(visits[key])):
        visit = visits[key]
        first = _first_record(visit)
        ended = visit.out.at if visit.out is not None else None
        previous_end = next(
            (item["ended_at"] for item in reversed(shown_visits) if item["step"] == visit.step),
            None,
        )
        arrival = next(
            (
                move
                for move in reversed(arrivals)
                if move.to_step == visit.step
                and (first is None or _when(move.at) <= _when(first))
                and (previous_end is None or _when(move.at) >= _when(previous_end))
            ),
            None,
        )
        started = arrival.at if arrival is not None else first
        shown = _show_visit(
            visit,
            started=started,
            ended=ended,
            is_open=(
                visit.out is None
                and open_visit is not None
                and (visit.step, visit.number) == tuple(open_visit)
            ),
            given_before=given_before,
            revoked=revoked_ids,
            kept=kept,
        )
        shown_visits.append(shown)
        entries.append((_when(started or ended), 1, shown))

    for move in loose_moves:
        entries.append((_when(move.at), 0, {"kind": MOVE, **_move(move, revoked_ids)}))
    for block in _blocks(block_facts):
        entries.append((_when(block["at"]), 3, block))

    entries.sort(key=lambda item: (item[0], item[1]))
    listed = [entry for _, _, entry in entries]
    runs_named = {
        run_id for entry in shown_visits for run_id in entry["runs"]
    }
    gone = sorted(run_id for run_id in runs_named if not kept.get(run_id, GONE).run)
    return {
        "task": dict(task),
        "instance": dict(instance) if instance is not None else None,
        "entries": listed,
        # Runs the ledger names whose record pruning removed: the ledger keeps
        # every visit, but their prompts, transcripts and events are gone.
        "runs_not_kept": gone,
    }


def _first_record(visit: _Visit) -> str | None:
    times = [fact.at for fact in visit.facts] + [move.at for move in visit.moves]
    if visit.out is not None:
        times.append(visit.out.at)
    return min(times, key=_when) if times else None


def _visit_sort_key(visit: _Visit) -> tuple[datetime, int]:
    return (_when(_first_record(visit)), visit.number)


def _show_visit(
    visit: _Visit,
    *,
    started: str | None,
    ended: str | None,
    is_open: bool,
    given_before: dict[str, tuple[int | None, list[Mapping[str, Any]]]],
    revoked: frozenset[str],
    kept: Mapping[str, RunKept],
) -> dict[str, Any]:
    runs: list[str] = []
    for run_id in [fact.run_id for fact in visit.facts] + [
        move.run_id for move in [*visit.moves, *([visit.out] if visit.out else [])]
    ]:
        if run_id and run_id not in runs:
            runs.append(run_id)
    given_facts = [fact for fact in visit.facts if fact.name == STEP_GIVEN]
    sent = {fact.run_id: fact.value for fact in visit.facts if fact.name == STEP_SENT}
    given = None
    if given_facts:
        latest = given_facts[-1]
        value = latest.value if isinstance(latest.value, Mapping) else {}
        parts = list(value.get("parts") or [])
        before = given_before.get(visit.step)
        compared, removed = _parts_compared(parts, before[1] if before else None)
        given = {
            "run_id": latest.run_id,
            "digest": value.get("digest"),
            "size": value.get("size"),
            "resumes_session": bool(value.get("resumes_session")),
            "compared_with_visit": before[0] if before else None,
            "parts": compared,
            "removed": removed,
            "files": list(value.get("files") or []),
            "fallback": value.get("fallback"),
            "sent": sent.get(latest.run_id),
            "started_from": latest.subject.commit,
        }
        given_before[visit.step] = (visit.number, parts)

    listed = [fact for fact in visit.facts if fact.name not in (STEP_GIVEN, STEP_SENT)]
    seen = [fact for fact in listed if fact.name == "review.command"]
    engine: list[dict[str, Any]] = []
    said: list[dict[str, Any]] = []
    for fact in listed:
        shown = _fact(fact)
        if fact.name == "review.tests":
            shown["checks"] = _test_checks(fact, seen)
        (engine if fact.level in ENGINE_LEVELS else said).append(shown)

    subject = commit_of(visit.out.subject) if visit.out is not None else None
    if subject is None:
        subject = next(
            (fact.subject.commit for fact in reversed(listed) if fact.subject.commit), None
        )
    return {
        "kind": VISIT,
        "step": visit.step,
        "visit": visit.number,
        "run_id": runs[-1] if runs else None,
        "runs": runs,
        "started_at": started,
        "ended_at": ended,
        "open": is_open,
        "started_from": given["started_from"] if given is not None else None,
        "subject": subject,
        "given": given,
        "engine": engine,
        "said": said,
        "moves": [_move(move, revoked) for move in visit.moves],
        "move_out": _move(visit.out, revoked) if visit.out is not None else None,
        # What is still kept of each of its runs: pruning removes a run's
        # record, prompt and events, never the ledger this is read from.
        "kept": {run_id: kept.get(run_id, GONE).as_dict() for run_id in runs},
    }


def _block_side(fact: Fact) -> dict[str, Any]:
    value = fact.value if isinstance(fact.value, Mapping) else {}
    return {
        "at": fact.at,
        "level": fact.level,
        "actor": fact.actor,
        "step": fact.step,
        "visit": fact.visit,
        "subject": fact.subject.as_dict(),
        **{key: value.get(key) for key in value},
    }


def _blocks(facts: Sequence[Fact]) -> list[dict[str, Any]]:
    """Each block with its end: a ``block.started`` paired with the ``block.ended`` after it.

    A block another replaced ends with the replacing one (``how``:
    ``replaced``). An end whose start is not on record (a block made before
    the ledger) is shown with no start.
    """

    blocks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for fact in facts:
        if fact.name == BLOCK_STARTED:
            started = _block_side(fact)
            if current is not None:
                current["ended"] = {
                    "at": fact.at,
                    "level": fact.level,
                    "actor": fact.actor,
                    "kind": current["started"].get("kind"),
                    "status": "blocked",
                    "how": "replaced",
                }
            current = {
                "kind": BLOCK,
                "at": fact.at,
                "block_kind": started.get("kind"),
                "scope": started.get("scope"),
                "started": started,
                "ended": None,
            }
            blocks.append(current)
        else:
            ended = _block_side(fact)
            if current is None:
                blocks.append(
                    {
                        "kind": BLOCK,
                        "at": fact.at,
                        "block_kind": ended.get("kind"),
                        "scope": None,
                        "started": None,
                        "ended": ended,
                    }
                )
            else:
                current["ended"] = ended
                current = None
    return blocks


__all__ = [
    "BLOCK",
    "CONFIRMED",
    "CONTRADICTED",
    "ENGINE_LEVELS",
    "FACT",
    "GONE",
    "MOVE",
    "NOT_COMPARED",
    "NOT_SEEN",
    "NO_EXIT",
    "RunKept",
    "SAID_LEVELS",
    "VISIT",
    "build_timeline",
]
