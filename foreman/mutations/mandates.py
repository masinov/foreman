"""A person puts the manager in charge of a project, changes that, and ends it (ADR manager-in-charge).

Only a person, signed in, who is an owner of the project or an administrator:
``authority.REQUIRED`` asks for the owner, and ``_by_a_person`` refuses the
manager, an agent and a script. A mandate ends by itself too
(``end_what_is_over``): at its time, when the work of its sprints is finished,
and when the person who gave it may no longer do what it allows.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from ..definitions.gate_steps import HUMAN_GATE_ROLE
from ..definitions.sprint_workflow import sprint_workflow
from ..definitions.workflows import CLOSE_SPRINT_ROLE, RUN_TASKS_ROLE
from ..domain.actors import person_actor
from ..domain.errors import ForemanError
from ..domain.mandates import (
    ENDED_AT_TIME,
    ENDED_BY_PERSON,
    ENDED_RIGHT_LOST,
    ENDED_WORK_FINISHED,
    Mandate,
    MandateError,
    clean_daily_limit,
    clean_goal,
    clean_until,
    work_is_finished,
)
from ..domain.models import Event, Project
from ..domain.people import Person
from ..store import ForemanStore
from . import authority
from .base import MutationBase, MutationError
from .sprint_workflow import TASKS_DONE

#: Who ends a mandate that ends by itself, as its record names it.
ENGINE = "foreman"

#: What a person may change of a running mandate.
MANDATE_FIELDS: tuple[str, ...] = ("goal", "sprint_ids", "until", "daily_limit_usd")

_Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# ── whether it still holds ───────────────────────────────────────────────


def giver_of(store: ForemanStore, mandate: Mandate) -> Person | None:
    """The person who gave it, while they may still do all it allows; else None."""

    person = store.get_person(mandate.giver_id or "")
    if person is None or person.is_disabled:
        return None
    return person if authority.allows(authority.role_in(store, person, mandate.project_id), authority.OWNER) else None


def _why_right_is_lost(store: ForemanStore, mandate: Mandate) -> str | None:
    if giver_of(store, mandate) is not None:
        return None
    person = store.get_person(mandate.giver_id or "")
    if person is not None and person.is_disabled:
        return "The person who gave it is disabled."
    return "The person who gave it is no longer an owner of the project or an administrator."


def _check_to_come(store: ForemanStore, project: Project, sprint_id: str) -> bool:
    """Whether an active sprint whose tasks are all finished still has a step of its own to run."""

    sprint, place = store.get_sprint(sprint_id), store.sprint_place(sprint_id)
    if sprint is None or place is None or sprint.status != "active":
        return False
    try:
        workflow = sprint_workflow(store, sprint, project=project)
    except ForemanError:
        return False
    if workflow is None:
        return False
    step = workflow.get_step(place.workflow_current_step or "")
    if step is not None and step.role == RUN_TASKS_ROLE:
        route = workflow.find_transition(step.id, TASKS_DONE)
        step = workflow.get_step(route.to_step) if route is not None else None
    return step is not None and step.role not in (HUMAN_GATE_ROLE, CLOSE_SPRINT_ROLE)


def _work_finished(store: ForemanStore, mandate: Mandate) -> bool:
    if not work_is_finished(store.covered_work(mandate.sprint_ids)):
        return False
    project = store.get_project(mandate.project_id)
    return project is None or not any(
        _check_to_come(store, project, sprint_id) for sprint_id in mandate.sprint_ids
    )


def why_over(
    store: ForemanStore, mandate: Mandate, now: datetime, *, reads_people: bool = True
) -> tuple[str, str] | None:
    """How a mandate nobody ended is over all the same, and why in a sentence; or None while it holds.

    Reads only. ``reads_people`` is False for a login that may not read the
    people, which decides nothing by the answer.
    """

    lost = _why_right_is_lost(store, mandate) if reads_people else None
    if lost is not None:
        return ENDED_RIGHT_LOST, lost
    if mandate.until_at is not None:
        over = datetime.fromisoformat(mandate.until_at.replace("Z", "+00:00")) <= now
        return (ENDED_AT_TIME, "Its time came.") if over else None
    if _work_finished(store, mandate):
        return ENDED_WORK_FINISHED, "The work of its sprints is finished."
    return None


def _write_end(
    store: ForemanStore, mandate: Mandate, *, kind: str, why: str, by: str, via: str, role: str, now: datetime
) -> Mandate:
    ended = replace(mandate, ended_at=now.isoformat(), ended_by=by, ended_kind=kind, ended_why=why)
    store.save_mandate(ended)
    _record(store, ended, "ended", by=by, via=via, role=role, now=now, reason=why)
    return ended


def _record(
    store: ForemanStore, mandate: Mandate, what: str, *, by: str, via: str, role: str, now: datetime, **payload: Any
) -> None:
    """One event of the project: a mandate given, changed or ended."""

    store.save_event(
        Event(
            id=f"evt-mandate-{what}-{uuid4().hex}",
            run_id=None,
            task_id=None,
            project_id=mandate.project_id,
            event_type=f"mandate.{what}",
            role_id=role,
            timestamp=now.isoformat(),
            payload={"by": by, "via": via, "mandate_id": mandate.id, **payload},
        )
    )


def end_if_over(store: ForemanStore, project_id: str, *, now: datetime) -> Mandate | None:
    """The project's running mandate, or None; one that is over is ended first.

    Inside the caller's ``atomic`` block: its row is locked, so what the
    caller decides next and a person's ending it come one after the other.
    """

    mandate = store.running_mandate(project_id, hold=True)
    if mandate is None:
        return None
    over = why_over(store, mandate, now)
    if over is None:
        return mandate
    _write_end(store, mandate, kind=over[0], why=over[1], by=ENGINE, via="engine", role="engine", now=now)
    return None


def end_what_is_over(store: ForemanStore, project_id: str, *, now: _Clock = _utc_now) -> Mandate | None:
    """The project's running mandate, or None; one that is over is ended, in a transaction of its own."""

    mandate = store.running_mandate(project_id)
    if mandate is None or why_over(store, mandate, now()) is None:
        return mandate
    with store.atomic():
        return end_if_over(store, project_id, now=now())


def end_mandates_without_right(store: ForemanStore, person_id: str, *, now: datetime) -> None:
    """End every mandate of a person who may no longer do what it allows.

    Called in the transaction that takes the right away, so there is no moment between the two.
    """

    for mandate in store.running_mandates_given_by(person_actor(person_id)):
        why = _why_right_is_lost(store, mandate)
        if why is not None:
            _write_end(store, mandate, kind=ENDED_RIGHT_LOST, why=why, by=ENGINE, via="engine", role="engine", now=now)


# ── a person's hand ──────────────────────────────────────────────────────


class MandateMutations(MutationBase):
    """Putting the manager in charge, changing that, and ending it."""

    def give_mandate(
        self,
        project: Project,
        *,
        goal: object,
        sprint_ids: object,
        until: object,
        daily_limit_usd: object,
    ) -> Mandate:
        """Put the manager in charge of a project. One mandate runs at a time."""

        giver = self._by_a_person()
        if self.person is None:
            raise authority.NotAllowed(
                "Sign in first (foreman login): the manager is put in charge by an owner of the "
                "project or an administrator, by name."
            )
        now = self._now()
        try:
            mandate = Mandate(
                id=f"mandate-{now.strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:8]}",
                project_id=project.id,
                goal=clean_goal(goal),
                sprint_ids=self._named_sprints(project, sprint_ids),
                until_at=clean_until(until, now=now),
                daily_limit_usd=clean_daily_limit(daily_limit_usd),
                given_by=giver,
                given_at=now.isoformat(),
            )
        except MandateError as exc:
            raise MutationError(str(exc)) from exc
        with self._one_transaction():
            if end_if_over(self.store, project.id, now=now) is not None:
                raise MutationError(
                    f"The manager is already in charge of {project.name}. Change that, or end it first."
                )
            self.store.save_mandate(mandate)
            self._record_mandate(mandate, "given")
        return mandate

    def change_mandate(self, project: Project, changes: Mapping[str, Any]) -> Mandate:
        """Change the goal, the sprints, the end or the day's limit of the running mandate."""

        by = self._by_a_person()
        unknown = sorted(set(changes) - set(MANDATE_FIELDS))
        if unknown:
            raise MutationError(f"A mandate has no {', '.join(unknown)} to change.")
        if not changes:
            raise MutationError("Say what to change: the goal, the sprints, the end or the day's limit.")
        with self._one_transaction():
            mandate = self._require_mandate(project)
            now = self._now()
            wanted: dict[str, Any] = {}
            try:
                if "goal" in changes:
                    wanted["goal"] = clean_goal(changes["goal"])
                if "sprint_ids" in changes:
                    wanted["sprint_ids"] = self._named_sprints(project, changes["sprint_ids"], mandate.sprint_ids)
                if "until" in changes:
                    wanted["until_at"] = clean_until(changes["until"], now=now)
                if "daily_limit_usd" in changes:
                    wanted["daily_limit_usd"] = clean_daily_limit(changes["daily_limit_usd"])
            except MandateError as exc:
                raise MutationError(str(exc)) from exc
            changed = replace(mandate, **wanted, changed_by=by, changed_at=now.isoformat())
            self.store.save_mandate(changed)
            self._record_mandate(changed, "changed", fields=sorted(wanted))
        return changed

    def end_mandate(self, project: Project, *, reason: str | None = None) -> Mandate:
        """End the running mandate: from now on every proposal waits for a person."""

        by = self._by_a_person()
        with self._one_transaction():
            mandate = self._require_mandate(project)
            # Read under its hold: after everything that was decided under it.
            now = self._now()
            return _write_end(
                self.store, mandate, kind=ENDED_BY_PERSON, why=(reason or "").strip() or "A person ended it.",
                by=by, via=self.via, role=self.role, now=now,
            )

    # ── shared ───────────────────────────────────────────────────────────

    def _by_a_person(self) -> str:
        """Who acts, as the record names them. Never the manager, an agent or a script."""

        actor = person_actor(self.person.id) if self.person is not None else self._who()
        if self.role != "human" or actor.startswith(("agent:", "token:", "worker:")) or not self.decides_gates:
            raise authority.NotAllowed(
                "Only a person, signed in, puts the manager in charge, changes that or ends it: "
                "an owner of the project or an administrator."
            )
        return actor

    def _require_mandate(self, project: Project) -> Mandate:
        mandate = self.store.running_mandate(project.id, hold=True)
        if mandate is None:
            raise MutationError(f"The manager is not in charge of {project.name}.")
        over = why_over(self.store, mandate, self._now())
        if over is not None:
            raise MutationError(f"The manager is no longer in charge of {project.name}. {over[1]}")
        return mandate

    def _named_sprints(self, project: Project, wanted: object, already: Sequence[str] = ()) -> tuple[str, ...]:
        """The sprints a mandate covers: of this project, and still to be finished (or covered already)."""

        if isinstance(wanted, str) or not isinstance(wanted, Sequence):
            raise MandateError("Name the sprints it covers, as a list of their ids.")
        ids = tuple(dict.fromkeys(str(item).strip() for item in wanted if str(item).strip()))
        if not ids:
            raise MandateError("Name at least one sprint the manager is in charge of.")
        for sprint_id in ids:
            sprint = self.store.get_sprint(sprint_id)
            if sprint is None or sprint.project_id != project.id or sprint.is_backlog:
                raise MandateError(f"There is no sprint {sprint_id} in {project.name}.")
            if sprint.status not in ("planned", "active") and sprint_id not in already:
                raise MandateError(f"Sprint {sprint.title!r} is {sprint.status}: there is nothing left to do in it.")
        return ids

    def _record_mandate(self, mandate: Mandate, what: str, **payload: Any) -> None:
        _record(
            self.store, mandate, what,
            by=mandate.changed_by if what == "changed" else mandate.given_by,
            via=self.via, role=self.role, now=self._now(),
            reason=mandate.goal,
            sprint_ids=list(mandate.sprint_ids),
            until=mandate.until_at,
            daily_limit_usd=mandate.daily_limit_usd,
            **payload,
        )


__all__ = [
    "MANDATE_FIELDS",
    "MandateMutations",
    "end_if_over",
    "end_mandates_without_right",
    "end_what_is_over",
    "giver_of",
    "why_over",
]
