"""Which records of the ledger a step's outcome was read from (ADR-0053 decision 2, FOR-301).

A move names them by id (``Transition.rested_on``), so a reader of the
ledger can say what a review's approve or a merge's success rested on
instead of guessing it from what stands beside the move. A record is a fact,
or a move where a move is what counted: a setting's approval of a merge
(``merge_approval=auto``) and a check a person passed over are moves, and no
fact holds them.

Only what the outcome was read from is named. An outcome read from the run
itself or from git (an agent's error, a merge conflict, a wait) names
nothing, and an empty list says so.

- An agent's step: the ``report.claims`` its ``done`` was read from.
- A planner's step: the ``tests.plan_checks_before`` of its plan, whether the
  plan went on or back.
- A review: its ``review.verdict`` and every ``review.command`` of the run.
- A test or command step: its ``tests.result`` (and the ``tests.plan_checks``
  beside it) or ``command.result``.
- A gate a person decided: the ``gate.decision`` (named by who writes both,
  ``mutations/gates.py``). One a setting answered: nothing; the move names
  the setting.
- The merge: see :func:`merge_records`.

Pure: the callers read the ledger.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from .facts import ENGINE_RAN, Fact
from .merge_requirements import MERGE_GUARD_FACT, approval_of
from .outcomes import DONE
from .plan_checks import PLAN_CHECKS
from .plan_checks_before import PLAN_CHECKS_BEFORE
from .transitions import Transition, fact_ref, move_ref

MERGE_LANDED = "merge.landed"
GATE_DECISION = "gate.decision"

#: The facts of a run that its step's outcome is read from, whatever the outcome.
_OF_ANY_OUTCOME = frozenset(
    {"review.verdict", "review.command", "tests.result", PLAN_CHECKS, PLAN_CHECKS_BEFORE, "command.result"}
)

#: The facts :func:`merge_records` reads, by name: what a caller asks the store for.
MERGE_FACTS: tuple[str, ...] = (MERGE_LANDED, MERGE_GUARD_FACT, GATE_DECISION)


def run_records(facts: Iterable[Fact], outcome: str) -> tuple[Mapping[str, str], ...]:
    """What an agent's, a test or a command step's ``outcome`` was read from, among its run's ``facts``."""

    return tuple(
        fact_ref(fact.id)
        for fact in facts
        if fact.name in _OF_ANY_OUTCOME or (fact.name == "report.claims" and outcome == DONE)
    )


def refused_guard(facts: Iterable[Fact]) -> tuple[Mapping[str, str], ...]:
    """The merge guard's evaluation among a run's ``facts``, when it refused: what a block was read from."""

    return tuple(
        fact_ref(fact.id) for fact in facts if fact.name == MERGE_GUARD_FACT and not _value(fact).get("passed")
    )


def merge_records(
    facts: Sequence[Fact], transitions: Sequence[Transition], merge_gates: Collection[str]
) -> tuple[Mapping[str, str], ...]:
    """What a merge that landed rested on: the merge, its approval, and what its guard was met by.

    The merge is the task's latest ``merge.landed``: the step's own, or the
    one on record when an earlier run landed it and the engine stopped before
    the move. The rest is about the commit it landed (``branch_head``): the
    latest approval at one of the merge's gates, a person's decision or a
    setting's move, whether or not the workflow requires it (the merge lands
    the commit its gate approved); and, from the guard's evaluation of that
    commit, the fact or move that met each requirement (the review, the
    tests), each override that passed one over, and the evaluation itself.

    A merge another task's carried rests on that merge alone: nothing of
    this branch was judged. Where no evaluation of the commit is on record
    (the guard is off, or the engine stopped before it was written), what it
    would have named is not guessed.
    """

    landed = next(
        (fact for fact in reversed(facts) if fact.name == MERGE_LANDED and fact.level == ENGINE_RAN), None
    )
    if landed is None:
        return ()
    named: list[Mapping[str, str]] = [fact_ref(landed.id)]
    commit = _value(landed).get("branch_head")
    if not commit or _value(landed).get("carried_by"):
        return tuple(named)
    named += approval_records(facts, transitions, commit, merge_gates)
    guard = next(
        (
            fact
            for fact in reversed(facts)
            if fact.name == MERGE_GUARD_FACT and fact.subject.commit == commit and _value(fact).get("passed")
        ),
        None,
    )
    if guard is not None:
        value = _value(guard)
        for entry in [*(value.get("requirements") or []), *(value.get("other_refusals") or [])]:
            if entry.get("fact_id"):
                named.append(fact_ref(entry["fact_id"]))
            elif entry.get("transition_id"):
                named.append(move_ref(entry["transition_id"]))
        named.append(fact_ref(guard.id))
    return _once(named)


def approval_records(
    facts: Sequence[Fact], transitions: Sequence[Transition], commit: str, merge_gates: Collection[str]
) -> tuple[Mapping[str, str], ...]:
    """The approval of ``commit`` that counts at ``merge_gates``: a person's decision or a setting's move."""

    approval = approval_of(facts, transitions, commit, merge_gates)
    if approval is None:
        return ()
    if approval.fact_id:
        return (fact_ref(approval.fact_id),)
    return (move_ref(approval.transition_id),) if approval.transition_id else ()


def _value(fact: Fact) -> Mapping[str, Any]:
    return fact.value if isinstance(fact.value, Mapping) else {}


def _once(named: Iterable[Mapping[str, str]]) -> tuple[Mapping[str, str], ...]:
    return tuple({(ref["kind"], ref["id"]): ref for ref in named}.values())


__all__ = [
    "GATE_DECISION",
    "MERGE_FACTS",
    "MERGE_LANDED",
    "approval_records",
    "merge_records",
    "refused_guard",
    "run_records",
]
