"""The manager put in charge of a project: reading it, giving it, changing it and ending it.

What the command line (``foreman manager``) and the API both show. The rules
are ``foreman.mutations.mandates``'s, and what the manager decides under it is
``foreman.manager.alone``'s.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..domain.mandates import Mandate
from ..domain.models import Project
from ..history.day_spending import day_spending
from ..mutations import MutationError
from ..mutations.mandates import why_over
from ..store import ForemanStore
from .base import Service
from .errors import InvalidRequestError

#: How many of the manager's decisions are shown when nobody says.
DECISIONS_SHOWN = 50


class MandateService(Service):
    """The manager in charge of a project, for a person's page or terminal."""

    def read(self, project_id: str, *, limit: int = DECISIONS_SHOWN) -> dict[str, Any]:
        """The running mandate, else the last one, with what the manager decided under it and today's spending."""

        return read_mandate(self.store, self._require_project(project_id), now=self._now(), limit=limit)

    def give(
        self,
        project_id: str,
        *,
        goal: object,
        sprint_ids: object,
        until: object,
        daily_limit_usd: object,
    ) -> dict[str, Any]:
        project = self._require_project(project_id)
        try:
            self._mutations().give_mandate(
                project, goal=goal, sprint_ids=sprint_ids, until=until, daily_limit_usd=daily_limit_usd
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.read(project_id)

    def change(self, project_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        try:
            self._mutations().change_mandate(self._require_project(project_id), changes)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.read(project_id)

    def end(self, project_id: str, *, reason: str | None = None) -> dict[str, Any]:
        try:
            self._mutations().end_mandate(self._require_project(project_id), reason=reason)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.read(project_id)


def read_mandate(
    store: ForemanStore, project: Project, *, now: datetime, limit: int = DECISIONS_SHOWN, reads_people: bool = True
) -> dict[str, Any]:
    """``{project_id, in_charge, mandate, spending, decisions, decisions_total}``.

    Nothing is written: a mandate that is over and that the engine has not
    ended yet is shown as over. ``reads_people`` is False for a login that may
    not read them (the manager's own session): whether the person still has
    the right is then not looked at.
    """

    running = store.running_mandate(project.id)
    mandate = running or next(iter(store.list_mandates(project.id, limit=1)), None)
    if mandate is None:
        return {
            "project_id": project.id, "in_charge": False, "mandate": None,
            "spending": None, "decisions": [], "decisions_total": 0,
        }
    over = why_over(store, mandate, now, reads_people=reads_people) if mandate.running else None
    in_charge = mandate.running and over is None
    return {
        "project_id": project.id,
        "in_charge": in_charge,
        "mandate": serialize_mandate(store, mandate, over=over),
        "spending": day_spending(store, mandate, now=now).as_dict() if in_charge else None,
        "decisions": [item.as_dict() for item in store.list_mandate_decisions(mandate.id, limit=limit)],
        "decisions_total": store.count_mandate_decisions(mandate.id),
    }


def serialize_mandate(
    store: ForemanStore, mandate: Mandate, *, over: tuple[str, str] | None = None
) -> dict[str, Any]:
    """One mandate as the API and ``--json`` show it; ``over`` is how one nobody ended yet is over."""

    sprints = []
    for sprint_id in mandate.sprint_ids:
        sprint = store.get_sprint(sprint_id)
        sprints.append(
            {
                "id": sprint_id,
                "title": sprint.title if sprint is not None else None,
                "status": sprint.status if sprint is not None else "deleted",
            }
        )
    return {
        "id": mandate.id,
        "project_id": mandate.project_id,
        "goal": mandate.goal,
        "sprints": sprints,
        # null: until the work of its sprints is finished.
        "until": mandate.until_at,
        "daily_limit_usd": mandate.daily_limit_usd,
        "given_by": mandate.given_by,
        "given_at": mandate.given_at,
        "changed_by": mandate.changed_by,
        "changed_at": mandate.changed_at,
        "running": mandate.running and over is None,
        "ended_at": mandate.ended_at,
        "ended_by": mandate.ended_by,
        "ended_kind": over[0] if over is not None else mandate.ended_kind,
        "ended_why": over[1] if over is not None else mandate.ended_why,
    }


__all__ = ["DECISIONS_SHOWN", "MandateService", "read_mandate", "serialize_mandate"]
