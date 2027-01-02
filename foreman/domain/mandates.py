"""A mandate: a person has put the manager in charge of a project (ADR manager-in-charge).

Until a person gives one, the manager proposes and a person confirms
(ADR-0022). While one runs, a proposal whose operations are all allowed
(``foreman.manager.alone``) is applied at once, recorded as the manager's
(:data:`MANAGER_ACTOR`) on behalf of the person who gave the mandate.

A mandate says what the manager is to reach (``goal``, in the person's
words), which sprints it covers, until when, and how much the project may
spend in a day. It ends when a person ends it, at its time or when the work of
its sprints is finished, and when the person who gave it may no longer do what
it allows. A project has one running at most.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any

from .actors import agent_actor, person_id_of
from .errors import ForemanError
from .models import FINISHED_TASK_STATUSES

#: Who a record names for what the manager decided itself.
MANAGER_ACTOR = agent_actor("manager")

#: The role recorded on what the manager decided itself, never a person's ``human``.
MANAGER_ROLE = "manager"

#: The longest goal a mandate keeps, in characters.
GOAL_LIMIT = 4000

#: What the command line and the API take for "until the work of its sprints is finished".
UNTIL_FINISHED = "finished"

#: Why a mandate ended.
ENDED_BY_PERSON = "person"
ENDED_AT_TIME = "time"
ENDED_WORK_FINISHED = "work_finished"
ENDED_RIGHT_LOST = "right_lost"
END_KINDS: tuple[str, ...] = (ENDED_BY_PERSON, ENDED_AT_TIME, ENDED_WORK_FINISHED, ENDED_RIGHT_LOST)


class MandateError(ForemanError):
    """A mandate that cannot be given as asked. The message says why."""


@dataclass(slots=True)
class Mandate:
    """One mandate, as it is stored."""

    id: str
    project_id: str
    goal: str
    #: The sprints it covers, named by the person.
    sprint_ids: tuple[str, ...]
    #: The time it ends, or None: when the work of its sprints is finished.
    until_at: str | None
    daily_limit_usd: float
    #: Who gave it, as a record names them (``person:<id>``).
    given_by: str
    given_at: str
    changed_by: str | None = None
    changed_at: str | None = None
    ended_at: str | None = None
    ended_by: str | None = None
    #: One of :data:`END_KINDS`.
    ended_kind: str | None = None
    #: Why it ended, in a sentence.
    ended_why: str | None = None
    #: The day and the limit a person was last told of (:func:`told_mark`).
    told_limit: str | None = None

    @property
    def running(self) -> bool:
        return self.ended_at is None

    @property
    def giver_id(self) -> str | None:
        """The id of the person who gave it."""

        return person_id_of(self.given_by)

    def covers(self, sprint_id: str | None) -> bool:
        return bool(sprint_id) and sprint_id in self.sprint_ids


@dataclass(frozen=True, slots=True)
class MandateDecision:
    """One operation the manager decided itself: what, about which tasks, and why."""

    id: str
    mandate_id: str
    project_id: str
    proposal_id: str
    #: Its place among the proposal's operations, from 0.
    position: int
    kind: str
    #: What was done, in plain words.
    what: str
    #: Why: the proposal's reason.
    why: str
    #: The person the mandate is of, as a record names them.
    on_behalf_of: str
    at: str
    task_ids: tuple[str, ...] = ()
    sprint_id: str | None = None
    #: The step a task was at, and the commit, for an answer, an unblock or a send-back.
    step: str | None = None
    subject: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "mandate_id": self.mandate_id,
            "proposal_id": self.proposal_id,
            "position": self.position,
            "kind": self.kind,
            "what": self.what,
            "why": self.why,
            "by": MANAGER_ACTOR,
            "on_behalf_of": self.on_behalf_of,
            "at": self.at,
            "task_ids": list(self.task_ids),
            "sprint_id": self.sprint_id,
            "step": self.step,
        }


# ── what a person says ───────────────────────────────────────────────────


def clean_goal(value: object) -> str:
    goal = value.strip() if isinstance(value, str) else ""
    if not goal:
        raise MandateError("Say what the manager is to reach: a goal is required.")
    if len(goal) > GOAL_LIMIT:
        raise MandateError(f"The goal has {len(goal)} characters; at most {GOAL_LIMIT} are kept.")
    return goal


def clean_daily_limit(value: object) -> float:
    """The dollars a day, above 0: a mandate always has a limit."""

    try:
        limit = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        limit = math.nan
    if isinstance(value, bool) or not math.isfinite(limit) or limit <= 0:
        raise MandateError("Say how much the project may spend in a day: a number of dollars above 0.")
    return limit


def clean_until(value: object, *, now: datetime) -> str | None:
    """When it ends: a time still to come, or None for ``finished``.

    A time with no zone is the server's, as the day's spending is.
    """

    text = value.strip() if isinstance(value, str) else ""
    if text.lower() == UNTIL_FINISHED:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise MandateError(
            f"Say until when: a time (2027-01-31T18:00), or `{UNTIL_FINISHED}` for when the work "
            "of its sprints is finished."
        ) from exc
    moment = moment.astimezone(timezone.utc)
    if moment <= now:
        raise MandateError("The time it ends has passed already; name one still to come.")
    return moment.isoformat()


# ── whether it is over ───────────────────────────────────────────────────


def work_is_finished(sprints: Sequence[tuple[str, Sequence[str]]]) -> bool:
    """Whether the work of the covered sprints is finished.

    Each is its status and its tasks' statuses. A sprint that is closed or
    cancelled is finished, and so is one all of whose tasks are done or
    cancelled; a planned sprint with no task yet is still to do. One that was
    deleted is not among them.
    """

    return all(
        status in ("completed", "cancelled")
        or (bool(tasks) and all(task in FINISHED_TASK_STATUSES for task in tasks))
        for status, tasks in sprints
    )


# ── the day ──────────────────────────────────────────────────────────────


def start_of_day(now: datetime) -> datetime:
    """Midnight of the server's time, of the day ``now`` is in."""

    return datetime.combine(now.astimezone().date(), time.min).astimezone()


def start_of_next_day(now: datetime) -> datetime:
    """The next midnight of the server's time."""

    today = now.astimezone().date()
    return datetime.combine(date.fromordinal(today.toordinal() + 1), time.min).astimezone()


def told_mark(now: datetime, limit_usd: float) -> str:
    """What a notice was about: this day, at this limit. A raised limit that is reached is told again."""

    return f"{now.astimezone().date().isoformat()} {limit_usd:.2f}"


@dataclass(frozen=True, slots=True)
class DaySpending:
    """What a project spent since midnight, against its mandate's limit."""

    mandate_id: str
    limit_usd: float
    runs_usd: float
    manager_usd: float
    since: str
    #: The next midnight of the server's time, when steps start again.
    until: str

    @property
    def spent_usd(self) -> float:
        return self.runs_usd + self.manager_usd

    @property
    def reached(self) -> bool:
        return self.spent_usd >= self.limit_usd

    def sentence(self) -> str:
        """Why no step starts, as the project says it."""

        return (
            f"The project spent ${self.spent_usd:.2f} today, and its limit is ${self.limit_usd:.2f} a day: "
            "no new step starts until tomorrow, or until a person raises the limit."
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "limit_usd": self.limit_usd,
            "spent_usd": round(self.spent_usd, 6),
            "runs_usd": round(self.runs_usd, 6),
            "manager_usd": round(self.manager_usd, 6),
            "since": self.since,
            "until": self.until,
            "reached": self.reached,
            "message": self.sentence() if self.reached else None,
        }


# ── the mark on every event ──────────────────────────────────────────────

_MARK: ContextVar[Mapping[str, str] | None] = ContextVar("foreman_mandate_mark", default=None)


@contextmanager
def decided_under(mandate: Mandate, *, proposal_id: str, why: str) -> Iterator[None]:
    """What is recorded inside is the manager's decision under ``mandate``.

    The store writes this on every event saved inside (``EventStore``), so no
    record of it, whichever part writes it, lacks the mandate, the person it
    is for and the sentence of why.
    """

    token = _MARK.set(
        {
            "mandate_id": mandate.id,
            "proposal_id": proposal_id,
            "on_behalf_of": mandate.giver_id or "",
            "mandate_why": why,
        }
    )
    try:
        yield
    finally:
        _MARK.reset(token)


def mandate_mark() -> Mapping[str, str]:
    """What an event saved now carries: empty outside a mandate's decision."""

    return _MARK.get() or {}




__all__ = [
    "ENDED_AT_TIME",
    "ENDED_BY_PERSON",
    "ENDED_RIGHT_LOST",
    "ENDED_WORK_FINISHED",
    "END_KINDS",
    "GOAL_LIMIT",
    "MANAGER_ACTOR",
    "MANAGER_ROLE",
    "UNTIL_FINISHED",
    "DaySpending",
    "Mandate",
    "MandateDecision",
    "MandateError",
    "clean_daily_limit",
    "clean_goal",
    "clean_until",
    "decided_under",
    "mandate_mark",
    "start_of_day",
    "start_of_next_day",
    "told_mark",
    "work_is_finished",
]
