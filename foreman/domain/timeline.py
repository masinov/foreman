"""A task's timeline: its visits, their runs, moves and facts, the engine's beside the agent's (ADR-0053, FOR-276).

The ledger (``transitions``, ``facts``) and the task's workflow instance are
read into one structure, :func:`build_timeline`, that ``foreman task
timeline`` prints and ``GET /api/v1/tasks/<id>/timeline`` returns (and
``--json`` prints, the same). Beside the ledger only the task's runs are
read (:class:`RunOnRecord`): when each started and what of it is still kept.
Pruning removes runs, their events and their prompts, never the ledger, so a
pruned task still has every visit, and the detail no longer kept is marked.

The timeline is a list of **entries** in the order they happened, each of
one kind:

- ``visit``: one visit of a step, keyed by the step and the visit's number
  (``tasks.step_visit_numbers``). A visit has one or more **runs** (a
  corrective retry is a second run of the same visit), and what was handed
  over belongs to a run: each run is listed with every ``step.given`` of it,
  every ``step.sent`` (what its attempts were sent after the hand-over) and
  every ``step.added`` (what a worker says it added). The visit starts at
  its earliest record (its runs' ``workflow.step_started``, else their
  start, and its first ledger record), not at the move that brought the
  task to the step, so a gate's visit starts when the gate was entered and
  a visit after a question, a quota pause or a block at the step starts
  after it. Its hand-over (its first run's
  ``step.given``, read whole: the fallback of one that resumes a session)
  is compared, part by part, with the step's last whole hand-over before
  it, never with a retry's short message. Its facts are in two groups,
  what the engine established (``engine_ran``, ``engine_saw``) and what was
  said (``worker_said``, ``agent_said``, ``person_said``), each with its
  actor, a review's claims about its tests shown with what the review check
  saw of them; the moves made while the task stayed at the step (a merge
  waiver); and its move out, with who made it, the records of the ledger its
  outcome was read from (``rested_on``: each with its level, actor and
  commit; null for a move written before moves named them), the conditions that held
  and, for a route a condition chose over the default, the default's step
  passed over and why; and the checks a person passed over.
- ``block``: a block and its end (``block.started``, ``block.ended``), with
  the kind, the scope and who.
- ``move``: a move out of no visit: the start of the workflow, an unblock
  from no step, a waiver given before the step was recorded, a move made
  from a step no visit of which had started, or after its visit had ended.
- ``fact``: a fact of no visit (a merge recorded by hand).
- ``decision``: what the manager decided about the task while it was in
  charge of the project: what, why, and the mandate with the person on whose
  behalf it was (ADR manager-in-charge). What came of it stands after it, in
  the moves, the blocks and the facts, as the manager's.

A visit is the records of one step and one number. Since migration 70 a
number is never given back, so they are one visit, whatever order a write
put them in (a gate a person decides writes its move, then its
``gate.decision``). Rows written before migration 70 was applied (its
``schema_migrations.applied_at``, ``numbered_since``) were numbered by the
cap's count, which a question, a quota or a set-back gave back, so two
visits of a step may carry one number: only those are read apart, by their
records (a fact after the visit's move out that names another run than the
move, or a new hand-over by another run after a block ended), and each is
marked ``shares_number``.

Every run of the task on record is shown once: in the visit whose records
name it; else, when no record of no visit names it, in the visit of its step
that was open when it started (the run that entered a gate and waited, a
step still running); else apart (``runs_apart``), each with what it is
(``as``): the task's ``filing`` (its ``file`` or ``intake`` run), a run
``before_ledger`` (it started before the ledger's first record, or there is
none: a run from before the ledgers were kept, or a record Foreman made
itself, which a task that has not started may have too), or a run ``of_no_visit`` (named only by a
move or a fact of no visit, or of no step a visit of which was open then: a
person's record of a block, an unblock or a move).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .activity import BUILTIN_PREFIX
from .facts import AGENT_SAID, ENGINE_RAN, ENGINE_SAW, PERSON_SAID, WORKER_SAID, Fact
from .given import STEP_ADDED, STEP_GIVEN, STEP_SENT
from .mandates import MANAGER_ACTOR, MandateDecision
from .merge_requirements import MERGE_GUARD_FACT
from .transitions import STEP, Transition, commit_of

#: The levels of what the engine established, and of what was said.
ENGINE_LEVELS: tuple[str, ...] = (ENGINE_RAN, ENGINE_SAW)
SAID_LEVELS: tuple[str, ...] = (WORKER_SAID, AGENT_SAID, PERSON_SAID)

#: A block's facts: shown between visits, not as a visit's facts.
BLOCK_STARTED = "block.started"
BLOCK_ENDED = "block.ended"

#: What was handed over to a run: listed with the run, not among the visit's facts.
HANDED_OVER: tuple[str, ...] = (STEP_GIVEN, STEP_SENT, STEP_ADDED)

#: The kinds of entry.
VISIT = "visit"
BLOCK = "block"
MOVE = "move"
FACT = "fact"
DECISION = "decision"

#: Where a visit's or a run's start was read from, best first.
FROM_STEP_STARTED = "step_started"  # the run's workflow.step_started event
FROM_RUN = "run"  # the run's record: when it started, else when it was created
FROM_MOVE = "move"  # the move that took a sprint to the step
FROM_LEDGER = "ledger"  # its first record in the ledger (the run and its events pruned)

#: The steps a task's filing is recorded under: that run is the filing, not a step it ran.
FILING_STEPS: frozenset[str] = frozenset({"file", "intake"})

#: What a run listed apart from the visits is (``runs_apart``).
FILING = "filing"  # the filing of the task
BEFORE_LEDGER = "before_ledger"  # started before the ledger's first record
OF_NO_VISIT = "of_no_visit"  # named by no visit's record, and of no visit open when it started

#: Which text of a hand-over a visit is compared by.
FROM_PROMPT = "prompt"
FROM_FALLBACK = "fallback"

#: What the review check made of a test the review says it ran (``review.tests``),
#: from what the engine saw of it (``review.command``, ``engine/verdict.py``).
CONFIRMED = "confirmed"  # said passed; the engine saw it exit 0
CONTRADICTED = "contradicted"  # said passed; the engine saw it fail
NO_EXIT = "no_exit_recorded"  # the engine saw it run, with no exit status to read
NOT_SEEN = "not_seen"  # the engine did not see the review run it
NOT_COMPARED = "not_compared"  # said failed or could not run: the check compares a pass only


@dataclass(frozen=True, slots=True)
class RunOnRecord:
    """What is still on record of one run beside the ledger: who ran it, on what and at what cost, when, what is kept.

    ``started_at`` is the run's start (else when it was created);
    ``step_started_at`` when its ``workflow.step_started`` event was written,
    while its events are kept. ``prompt`` and ``events`` say whether its
    prompt and its events are still kept.
    """

    id: str
    role_id: str | None = None
    step: str | None = None
    status: str | None = None
    backend: str | None = None
    model: str | None = None
    cost_usd: float | None = None
    started_at: str | None = None
    step_started_at: str | None = None
    prompt: bool = False
    events: bool = False

    @classmethod
    def of(cls, row: Mapping[str, Any]) -> "RunOnRecord":
        return cls(**{name: row.get(name) for name in cls.__dataclass_fields__ if name in row})

    @property
    def builtin(self) -> bool:
        """A built-in step's run (the tests, a gate, the merge): it never had a prompt."""

        return bool(self.role_id and self.role_id.startswith(BUILTIN_PREFIX))

    @property
    def at(self) -> str | None:
        """When it started, best known: its ``workflow.step_started``, else its record's start."""

        return self.step_started_at or self.started_at

    def brief(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role_id": self.role_id,
            "step": self.step,
            "status": self.status,
            "started_at": self.started_at,
        }


def _kept(record: RunOnRecord | None, *, given: bool) -> dict[str, bool | None]:
    """What is still kept of a run: its record, its prompt and its events.

    ``prompt`` is null for a run that never had one: a built-in step's, or a
    pruned run with no ``step.given`` on record.
    """

    if record is None:
        return {"run": False, "prompt": False if given else None, "events": False}
    return {"run": True, "prompt": None if record.builtin else record.prompt, "events": record.events}


def _when(text: str | None) -> datetime:
    """A recorded time, for ordering; one that cannot be read sorts first."""

    if not text:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _by_id(transitions: Sequence[Transition], facts: Sequence[Fact]) -> dict[str, Fact | Transition]:
    return {record.id: record for record in [*transitions, *facts]}


def _ends_visit(move: Transition) -> bool:
    """Whether ``move`` leaves the visit it is made from.

    A move to another step does; so does the step's own outcome sending it to
    the same step again (a route back to itself, a retry with another model,
    a question answered). A person's move that leaves the task where it is (a
    merge waiver) does not.
    """

    return move.to_step != move.from_step or move.made_by == STEP




def _not_taken(
    move: Transition, not_held: Sequence[str], routes: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The steps the conditional routes tried before the default lead to, each with its conditions that did not hold.

    ``routes`` are those of the workflow as it was pinned for the instance
    the move belongs to. A route is named only when the move's record holds
    a condition of it that did not hold.
    """

    trigger = (move.facts or {}).get("trigger")
    found: list[dict[str, Any]] = []
    for route in routes:
        if route.get("from") != move.from_step or route.get("trigger") != trigger:
            continue
        why = [text for text in route.get("when") or [] if text in not_held]
        if why and route.get("to") != move.to_step:
            found.append({"step": route.get("to"), "why": why})
    return found


def _conditions(move: Transition, routes: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any] | None:
    """The conditions a route a condition chose read, and the steps passed over (ADR-0053 decision 2)."""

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
        # Where the routes that did not hold lead, when the default was taken.
        "not_taken": [
            {**route, "why": [{"condition": text, "value": values.get(text)} for text in route["why"]]}
            for route in _not_taken(move, facts.get("not_held") or [], routes)
        ]
        if facts.get("default")
        else [],
    }
    if facts.get("changes") is not None:
        conditions["changes"] = facts.get("changes")
    if not facts.get("default") and move.default_step != move.to_step:
        # The route the conditions chose went elsewhere than the default: the
        # default's step was passed over, and the conditions that held are why.
        conditions["passed_over_step"] = {"step": move.default_step, "why": held}
    return conditions


@dataclass(frozen=True, slots=True)
class _Ledger:
    """What a move is read with beside itself: the overrides withdrawn, its pinned workflow's routes, the records it names."""

    revoked: frozenset[str]
    instance_id: str | None = None
    routes: Sequence[Mapping[str, Any]] = ()
    #: The owner's facts and moves by id: what a move names is read from them.
    by_id: Mapping[str, Fact | Transition] = field(default_factory=dict)

    def routes_of(self, move: Transition) -> Sequence[Mapping[str, Any]]:
        return self.routes if self.instance_id and move.instance_id == self.instance_id else ()


def _rested_on(move: Transition, ledger: _Ledger) -> list[dict[str, Any]] | None:
    """The records ``move`` names as what its outcome was read from, each with who established it and its commit.

    None for a move written before moves named them: which they were is not
    on record, and is not worked out from what stands beside the move. A
    record that is a move (a setting's approval, a check a person passed
    over) has who made it as its level and its outcome as its name.
    """

    if move.rested_on is None:
        return None
    shown: list[dict[str, Any]] = []
    for ref in move.rested_on:
        record = ledger.by_id.get(ref["id"])
        entry: dict[str, Any] = {"kind": ref["kind"], "id": ref["id"], "on_record": record is not None}
        if isinstance(record, Fact):
            entry.update(
                name=record.name, level=record.level, step=record.step, subject=record.subject.as_dict()
            )
        elif record is not None:
            commit = commit_of(record.subject)
            entry.update(
                name=record.outcome,
                level=record.made_by,
                step=record.from_step,
                subject={"commit": commit} if commit else {},
            )
        if record is not None:
            entry.update(actor=record.actor, visit=record.visit, at=record.at)
        shown.append(entry)
    return shown


def _move(move: Transition, ledger: _Ledger) -> dict[str, Any]:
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
        "conditions": _conditions(move, ledger.routes_of(move)),
        "rested_on": _rested_on(move, ledger),
        "led_to": dict(move.led_to) if move.led_to is not None else None,
        "passed_over": [dict(entry) for entry in move.passed_over or ()],
    }
    if move.passed_over:
        # A person may withdraw what an override passed over; the move stays.
        shown["revoked"] = move.id in ledger.revoked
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


def _decision(decision: MandateDecision) -> dict[str, Any]:
    return {
        "kind": DECISION,
        "id": decision.id,
        "at": decision.at,
        "actor": MANAGER_ACTOR,
        "on_behalf_of": decision.on_behalf_of,
        "operation": decision.kind,
        "what": decision.what,
        "why": decision.why,
        "mandate_id": decision.mandate_id,
        "proposal_id": decision.proposal_id,
    }


def _merge_guard_summary(fact: Fact) -> dict[str, list[dict[str, Any]]]:
    """Group a ``merge.guard`` fact's requirements by how each was settled.

    Separates requirements met by what the engine ran or saw (``ENGINE_LEVELS``)
    from those met by what was said (``agent_said``, ``person_said``,
    ``worker_said``, or ``policy``), beside any passed over, unmet, or not
    applicable.
    """

    value = fact.value if isinstance(fact.value, Mapping) else {}
    entries = value.get("requirements") if isinstance(value.get("requirements"), list) else []
    summary: dict[str, list[dict[str, Any]]] = {
        "met_by_engine": [],
        "met_by_said": [],
        "passed_over": [],
        "unmet": [],
        "not_applicable": [],
    }
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        item = dict(entry)
        status = item.get("status")
        if status == "met":
            bucket = "met_by_engine" if item.get("level") in ENGINE_LEVELS else "met_by_said"
            summary[bucket].append(item)
        elif status == "passed_over":
            summary["passed_over"].append(item)
        elif status == "not_applicable":
            summary["not_applicable"].append(item)
        else:
            summary["unmet"].append(item)
    return summary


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
    facts: list[Fact] = field(default_factory=list)
    moves: list[Transition] = field(default_factory=list)
    out: Transition | None = None
    #: Another visit of the step carries the same number (rows numbered before migration 70).
    shares_number: bool = False
    #: The runs no record names that started while the visit was open.
    assigned: list[str] = field(default_factory=list)

    def run_ids(self) -> list[str | None]:
        """The visit's runs: those its records name, in the order they first appear (None for
        a hand-over of no run), then those that started while it was open."""

        named: list[str | None] = []
        records: list[Fact | Transition] = [*self.facts, *self.moves, *([self.out] if self.out else [])]
        for record in records:
            run_id = record.run_id
            if run_id is None and not (isinstance(record, Fact) and record.name in HANDED_OVER):
                continue
            if run_id not in named:
                named.append(run_id)
        return named + [run_id for run_id in self.assigned if run_id not in named]

    def first_record(self) -> str | None:
        times = [fact.at for fact in self.facts] + [move.at for move in self.moves]
        if self.out is not None:
            times.append(self.out.at)
        return min(times, key=_when) if times else None


def _record_order(record: Fact | Transition) -> tuple[datetime, int, int]:
    # A fact is written before the move of the same write.
    return (_when(record.at), 0 if isinstance(record, Fact) else 1, record.seq or 0)


def _visits_of(
    records: Sequence[Fact | Transition],
    block_ends: Sequence[datetime],
    numbered_since: datetime | None,
) -> tuple[list[_Visit], list[Transition]]:
    """The records of one step and number, read into visits; and the moves of none.

    They are one visit, unless a record of them was written before migration
    70 was applied (``numbered_since``): then one number could be two
    visits', and a fact after the visit's move out that names another run
    than the move, or a new hand-over by another run after a block ended,
    starts the next. A move made after the visit ended is of no visit.
    """

    if not records:
        return [], []
    first = records[0]
    step = first.step if isinstance(first, Fact) else first.from_step
    number = first.visit
    assert step is not None and number is not None
    ordered = sorted(records, key=_record_order)
    old = numbered_since is not None and any(_when(record.at) < numbered_since for record in ordered)
    visits: list[_Visit] = []
    loose: list[Transition] = []
    current: _Visit | None = None
    for record in ordered:
        if isinstance(record, Fact):
            if current is None or (old and _starts_next(current, record, block_ends)):
                current = _Visit(step=step, number=number)
                visits.append(current)
            current.facts.append(record)
            continue
        if current is None:
            current = _Visit(step=step, number=number)
            visits.append(current)
        if current.out is not None:
            # Made from the step after its visit had ended (before the next began).
            loose.append(record)
        elif _ends_visit(record):
            current.out = record
        else:
            current.moves.append(record)
    if len(visits) > 1:
        for visit in visits:
            visit.shares_number = True
    return visits, loose


def _starts_next(visit: _Visit, fact: Fact, block_ends: Sequence[datetime]) -> bool:
    """Whether ``fact``, of a number written before migration 70, is the next visit's.

    A fact after the visit's move out is, unless it names the run the move
    names (the same write: a gate's decision and its move); so is a new
    hand-over by another run after a block ended.
    """

    if visit.out is not None:
        return fact.run_id != visit.out.run_id
    return _new_hand_over(visit, fact, block_ends)


def _new_hand_over(visit: _Visit, fact: Fact, block_ends: Sequence[datetime]) -> bool:
    """Whether ``fact`` is a hand-over to another run after a block that ended since ``visit``'s facts."""

    if fact.name != STEP_GIVEN or not visit.facts:
        return False
    if fact.run_id in {earlier.run_id for earlier in visit.facts}:
        return False
    last = max(_when(earlier.at) for earlier in visit.facts)
    at = _when(fact.at)
    return any(last < ended <= at for ended in block_ends)


def build_timeline(
    *,
    task: Mapping[str, Any],
    instance: Mapping[str, Any] | None,
    transitions: Sequence[Transition],
    facts: Sequence[Fact],
    revoked: Iterable[str] = (),
    runs: Iterable[RunOnRecord] = (),
    numbered_since: str | None = None,
    routes: Sequence[Mapping[str, Any]] = (),
    decisions: Iterable[MandateDecision] = (),
) -> dict[str, Any]:
    """The timeline of one task, from its ledger, its instance and its runs (see the module).

    ``task`` is what names the task (``id``, ``task_key``, ``title``,
    ``status``, ``workflow_current_step``, ``open_visit``: the step and the
    number of the visit the task is at, or None). ``runs`` are the runs
    still on record of the task and of the ledger; a run the ledger names
    that is not among them is gone. ``numbered_since`` is when migration 70
    was applied: a record written before it may share its number with
    another visit's; None reads every number as one visit's. ``routes`` are
    the conditional routes of the instance's pinned workflow
    (``text_conditional_routes``), which name the steps a default route
    passed over. ``decisions`` are what the manager in charge decided about
    the task.
    """

    ledger = _Ledger(frozenset(revoked), str(instance["id"]) if instance is not None else None, tuple(routes), _by_id(transitions, facts))
    records = {run.id: run for run in runs}
    since = _when(numbered_since) if numbered_since else None

    groups: dict[tuple[str, int], list[Fact | Transition]] = {}
    entries: list[tuple[datetime, int, dict[str, Any]]] = []
    loose_moves: list[Transition] = []
    for move in transitions:
        if move.from_step is None or move.visit is None:
            # From no step, or from a step no visit of which had started.
            loose_moves.append(move)
        else:
            groups.setdefault((move.from_step, move.visit), []).append(move)

    block_facts: list[Fact] = []
    loose_facts: list[Fact] = []
    for fact in facts:
        if fact.name in (BLOCK_STARTED, BLOCK_ENDED):
            block_facts.append(fact)
        elif fact.step is None or fact.visit is None:
            loose_facts.append(fact)
            entries.append((_when(fact.at), 2, {"kind": FACT, **_fact(fact)}))
        else:
            groups.setdefault((fact.step, fact.visit), []).append(fact)
    block_ends = sorted(_when(fact.at) for fact in block_facts if fact.name == BLOCK_ENDED)

    visits: list[_Visit] = []
    for group in groups.values():
        read, loose = _visits_of(group, block_ends, since)
        visits.extend(read)
        loose_moves.extend(loose)

    open_visit = task.get("open_visit")
    open_key = tuple(open_visit) if open_visit is not None else None
    apart = _place_runs(
        visits,
        records,
        open_key=open_key,
        loose=[*loose_moves, *loose_facts, *block_facts],
        ledger_began=min(
            (_when(record.at) for record in [*transitions, *facts]), default=None
        ),
    )

    starts = {id(visit): _visit_start(visit, records) for visit in visits}
    visits.sort(key=lambda visit: (_when(starts[id(visit)][0]), visit.number))
    last_of_key = {(visit.step, visit.number): visit for visit in visits}
    handed_over: dict[str, dict[str, Any]] = {}
    shown_visits: list[dict[str, Any]] = []
    for visit in visits:
        started, read_from = starts[id(visit)]
        shown = _show_visit(
            visit,
            started=started,
            start_read_from=read_from,
            is_open=(
                visit.out is None
                and open_key == (visit.step, visit.number)
                and last_of_key[(visit.step, visit.number)] is visit
            ),
            handed_over=handed_over,
            ledger=ledger,
            records=records,
        )
        shown_visits.append(shown)
        entries.append((_when(started or shown["ended_at"]), 1, shown))

    for move in loose_moves:
        entries.append((_when(move.at), 0, {"kind": MOVE, **_move(move, ledger)}))
    for block in _blocks(block_facts):
        entries.append((_when(block["at"]), 3, block))
    for decision in decisions:
        entries.append((_when(decision.at), 0, _decision(decision)))

    entries.sort(key=lambda item: (item[0], item[1]))
    gone = {
        run["id"] for entry in shown_visits for run in entry["runs"] if run["id"] and not run["kept"]["run"]
    }
    gone |= {run["id"] for run in apart if not run["kept"]["run"]}
    return {
        "task": dict(task),
        "instance": dict(instance) if instance is not None else None,
        "entries": [entry for _, _, entry in entries],
        # Runs the ledger names whose record pruning removed: the ledger keeps
        # every visit, but their prompts, transcripts and events are gone.
        "runs_not_kept": sorted(gone),
        # The runs of no visit, each with what it is: every run of the task is
        # in a visit's runs or here, once.
        "runs_apart": apart,
    }


def build_sprint_visits(
    *,
    instance: Mapping[str, Any],
    transitions: Sequence[Transition],
    facts: Sequence[Fact],
    runs: Iterable[RunOnRecord] = (),
    revoked: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """A sprint's visits of its workflow's steps, in order, in the shape of a task's timeline.

    A sprint enters a step at the move that takes it there (``SprintPlace``),
    so that move is when a visit starts (``start_read_from`` ``move``) and the
    next is when it ends. The last is ``open`` while the sprint is at its
    step, which no other record may say: its tasks step has no run of its
    own. A move from no step (the start, a reopening) and a fact of no visit
    are entries of their own. ``runs`` are those of the sprint's instance (a
    check's), each in the visit of its step it started in.
    """

    ledger = _Ledger(frozenset(revoked), str(instance["id"]), by_id=_by_id(transitions, facts))
    records = {run.id: run for run in runs}
    ordered = sorted(transitions, key=lambda move: move.seq or 0)
    entries: list[tuple[datetime, int, dict[str, Any]]] = []
    entered: list[tuple[_Visit, Transition]] = []
    counted: dict[str, int] = {}
    for move in ordered:
        if entered and entered[-1][0].out is None and move.from_step == entered[-1][0].step:
            entered[-1][0].out = move
        else:
            entries.append((_when(move.at), 0, {"kind": MOVE, **_move(move, ledger)}))
        if move.to_step is not None:
            counted[move.to_step] = counted.get(move.to_step, 0) + 1
            entered.append((_Visit(step=move.to_step, number=counted[move.to_step]), move))
    by_key = {(visit.step, visit.number): visit for visit, _ in entered}
    for fact in facts:
        visit = by_key.get((fact.step or "", fact.visit or 0))
        if visit is None:
            entries.append((_when(fact.at), 2, {"kind": FACT, **_fact(fact)}))
        else:
            visit.facts.append(fact)
    named = {run_id for visit, _ in entered for run_id in visit.run_ids() if run_id}
    for record in records.values():
        if record.id in named:
            continue
        for visit, into in reversed(entered):
            if visit.step == record.step and _when(into.at) <= _when(record.at):
                visit.assigned.append(record.id)
                break
    for visit, into in entered:
        shown = _show_visit(
            visit,
            started=into.at,
            start_read_from=FROM_MOVE,
            is_open=visit.out is None,
            handed_over={},
            ledger=ledger,
            records=records,
        )
        entries.append((_when(into.at), 1, shown))
    # Entries of one instant keep the order they were made in: the sort is stable.
    entries.sort(key=lambda item: (item[0], item[1]))
    return [entry for _, _, entry in entries]


def _place_runs(
    visits: list[_Visit],
    records: Mapping[str, RunOnRecord],
    *,
    open_key: tuple[Any, ...] | None,
    loose: Sequence[Fact | Transition],
    ledger_began: datetime | None,
) -> list[dict[str, Any]]:
    """Put each run on record that no visit's record names in the visit open when it started.

    Returns the runs of no visit (``runs_apart``), each with what it is. A
    run named only by a record of no visit (a move from no step, a fact of
    no step, a block) is of no visit. The visit the task is at now is added
    when a run of it is on record and nothing of it is yet in the ledger (a
    step still running, a gate waiting for a person).
    """

    in_visits = {run_id for visit in visits for run_id in visit.run_ids() if run_id}
    named_apart: dict[str, list[str]] = {}
    for record in loose:
        if record.run_id and record.run_id not in in_visits:
            named_apart.setdefault(record.run_id, []).append(record.id)

    waiting: _Visit | None = None
    if open_key is not None and not any((visit.step, visit.number) == open_key for visit in visits):
        waiting = _Visit(step=str(open_key[0]), number=int(open_key[1]))
    windows = _windows([*visits, *([waiting] if waiting is not None else [])], records)

    apart: list[dict[str, Any]] = []
    for record in records.values():
        if record.id in in_visits:
            continue
        if record.id in named_apart:
            apart.append(_apart(record.id, record, OF_NO_VISIT, named_apart[record.id]))
            continue
        if record.step in FILING_STEPS:
            apart.append(_apart(record.id, record, FILING))
            continue
        at = _when(record.at) if record.at else None
        if at is None or ledger_began is None or at < ledger_began:
            apart.append(_apart(record.id, record, BEFORE_LEDGER if at is not None else OF_NO_VISIT))
            continue
        visit = next(
            (visit for visit, low, high in windows.get(record.step or "", []) if low < at <= high), None
        )
        if visit is None:
            apart.append(_apart(record.id, record, OF_NO_VISIT))
        else:
            visit.assigned.append(record.id)
    for run_id, named_by in named_apart.items():
        if run_id not in records:
            apart.append(_apart(run_id, None, OF_NO_VISIT, named_by))
    if waiting is not None and waiting.assigned:
        visits.append(waiting)
    apart.sort(key=lambda run: (_when(run["started_at"]), run["id"]))
    return apart


def _windows(
    visits: Sequence[_Visit], records: Mapping[str, RunOnRecord]
) -> dict[str, list[tuple[_Visit, datetime, datetime]]]:
    """When each visit of a step was open, by step: from the end of the one before to its own end.

    A visit with no move out was open until the next visit of the step
    began (a quota pause leaves no move), or still is.
    """

    earliest = datetime.min.replace(tzinfo=timezone.utc)
    latest = datetime.max.replace(tzinfo=timezone.utc)
    by_step: dict[str, list[tuple[datetime, int, _Visit]]] = {}
    for visit in visits:
        started = _visit_start(visit, records)[0]
        by_step.setdefault(visit.step, []).append(
            (_when(started) if started else latest, visit.number, visit)
        )
    windows: dict[str, list[tuple[_Visit, datetime, datetime]]] = {}
    for step, listed in by_step.items():
        listed.sort(key=lambda item: (item[0], item[1]))
        low = earliest
        shown: list[tuple[_Visit, datetime, datetime]] = []
        for index, (_, _, visit) in enumerate(listed):
            if visit.out is not None:
                high = _when(visit.out.at)
            elif index + 1 < len(listed) and listed[index + 1][0] != latest:
                high = listed[index + 1][0] - _INSTANT
            else:
                high = latest
            shown.append((visit, low, high))
            low = high
        windows[step] = shown
    return windows


#: The least step between two recorded times.
_INSTANT = datetime.resolution


def _apart(
    run_id: str, record: RunOnRecord | None, what: str, named_by: Sequence[str] = ()
) -> dict[str, Any]:
    """A run listed apart from the visits, with what it is and the records of no visit that name it."""

    brief = (
        record.brief()
        if record is not None
        else {"id": run_id, "role_id": None, "step": None, "status": None, "started_at": None}
    )
    return {**brief, "as": what, "named_by": list(named_by), "kept": _kept(record, given=False)}


def _run_start(
    run_id: str | None, visit: _Visit, records: Mapping[str, RunOnRecord]
) -> tuple[str | None, str | None]:
    """When a run of ``visit`` started, and where that was read from."""

    record = records.get(run_id) if run_id else None
    if record is not None and record.step_started_at:
        return record.step_started_at, FROM_STEP_STARTED
    if record is not None and record.started_at:
        return record.started_at, FROM_RUN
    times = [fact.at for fact in visit.facts if fact.run_id == run_id] + [
        move.at for move in [*visit.moves, *([visit.out] if visit.out else [])] if move.run_id == run_id
    ]
    return (min(times, key=_when), FROM_LEDGER) if times else (None, None)


def _visit_start(visit: _Visit, records: Mapping[str, RunOnRecord]) -> tuple[str | None, str | None]:
    """The visit's earliest record: its runs' starts (their ``workflow.step_started``) and its ledger records.

    So a gate's visit starts when the gate was entered, not when the person
    decided.
    """

    starts = [
        start
        for start in (_run_start(run_id, visit, records) for run_id in visit.run_ids())
        if start[0] is not None
    ]
    first = visit.first_record()
    if first is not None:
        starts.append((first, FROM_LEDGER))
    if not starts:
        return None, None
    # At one instant, the run's own record is the better source.
    return min(starts, key=lambda start: (_when(start[0]), start[1] == FROM_LEDGER))


def _hand_over_whole(value: Mapping[str, Any]) -> tuple[list[Mapping[str, Any]], str]:
    """The parts of a hand-over read whole, and from which text.

    A hand-over with a fallback is a short message to a session it resumes
    (an answer, a retry's instruction), and the fallback is the whole prompt
    the step starts with if the backend refuses the session: it is read by
    its fallback. Any other is whole by its own prompt, including one that
    resumes its session with the whole prompt (a developer's visit after a
    review's deny), which needs no fallback.
    """

    fallback = value.get("fallback")
    if value.get("resumes_session") and isinstance(fallback, Mapping):
        return list(fallback.get("parts") or []), FROM_FALLBACK
    return list(value.get("parts") or []), FROM_PROMPT


def _show_run(
    run_id: str | None, visit: _Visit, records: Mapping[str, RunOnRecord]
) -> dict[str, Any]:
    mine = [fact for fact in visit.facts if fact.run_id == run_id]
    given = [_fact(fact) for fact in mine if fact.name == STEP_GIVEN]
    started, read_from = _run_start(run_id, visit, records)
    record = records.get(run_id) if run_id else None
    return {
        "id": run_id,
        "role_id": record.role_id if record is not None else None,
        "backend": record.backend if record is not None else None,
        "model": record.model if record is not None else None,
        "cost_usd": record.cost_usd if record is not None else None,
        "started_at": started,
        "start_read_from": read_from,
        "given": given,
        "sent": [_fact(fact) for fact in mine if fact.name == STEP_SENT],
        "added": [_fact(fact) for fact in mine if fact.name == STEP_ADDED],
        # What is still kept of it: pruning removes a run's record, prompt
        # and events, never the ledger this is read from.
        "kept": _kept(record, given=bool(given)),
    }


def _show_visit(
    visit: _Visit,
    *,
    started: str | None,
    start_read_from: str | None,
    is_open: bool,
    handed_over: dict[str, dict[str, Any]],
    ledger: _Ledger,
    records: Mapping[str, RunOnRecord],
) -> dict[str, Any]:
    runs = [_show_run(run_id, visit, records) for run_id in visit.run_ids()]
    runs.sort(key=lambda run: _when(run["started_at"]))

    given = None
    hand_over = next((run for run in runs if run["given"]), None)
    if hand_over is not None:
        fact = hand_over["given"][-1]
        value = fact["value"] if isinstance(fact["value"], Mapping) else {}
        parts, read_from = _hand_over_whole(value)
        before = handed_over.get(visit.step)
        compared, removed = _parts_compared(parts, before["parts"] if before else None)
        handed_over[visit.step] = {"visit": visit.number, "run_id": hand_over["id"], "parts": parts}
        given = {
            "run_id": hand_over["id"],
            "read_from": read_from,
            "compared_with_visit": before["visit"] if before else None,
            "compared_with_run": before["run_id"] if before else None,
            "parts": compared,
            "removed": removed,
        }

    listed = [fact for fact in visit.facts if fact.name not in HANDED_OVER]
    seen = [fact for fact in listed if fact.name == "review.command"]
    engine: list[dict[str, Any]] = []
    said: list[dict[str, Any]] = []
    for fact in listed:
        shown = _fact(fact)
        if fact.name == "review.tests":
            shown["checks"] = _test_checks(fact, seen)
        elif fact.name == MERGE_GUARD_FACT:
            shown["guard"] = _merge_guard_summary(fact)
        (engine if fact.level in ENGINE_LEVELS else said).append(shown)

    subject = commit_of(visit.out.subject) if visit.out is not None else None
    if subject is None:
        subject = next(
            (fact.subject.commit for fact in reversed(listed) if fact.subject.commit), None
        )
    started_from = None
    if hand_over is not None:
        started_from = (hand_over["given"][0]["subject"] or {}).get("commit")
    return {
        "kind": VISIT,
        "step": visit.step,
        "visit": visit.number,
        "shares_number": visit.shares_number,
        "run_id": runs[-1]["id"] if runs else None,
        "runs": runs,
        "started_at": started,
        "start_read_from": start_read_from,
        "ended_at": visit.out.at if visit.out is not None else None,
        "open": is_open,
        "started_from": started_from,
        "subject": subject,
        "given": given,
        "engine": engine,
        "said": said,
        "moves": [_move(move, ledger) for move in visit.moves],
        "move_out": _move(visit.out, ledger) if visit.out is not None else None,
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
    "BEFORE_LEDGER",
    "BLOCK",
    "CONFIRMED",
    "CONTRADICTED",
    "ENGINE_LEVELS",
    "FACT",
    "FILING",
    "FILING_STEPS",
    "FROM_FALLBACK",
    "FROM_LEDGER",
    "FROM_PROMPT",
    "FROM_RUN",
    "FROM_STEP_STARTED",
    "HANDED_OVER",
    "MOVE",
    "NOT_COMPARED",
    "NOT_SEEN",
    "NO_EXIT",
    "OF_NO_VISIT",
    "RunOnRecord",
    "SAID_LEVELS",
    "VISIT",
    "build_timeline",
]
