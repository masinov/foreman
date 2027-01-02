"""The day's limit of a project the manager is in charge of: no step starts once it is reached.

Asked before every step, of a task and of a sprint, and before a task is
chosen. A step under way finishes. The project goes on by itself the next day,
or when a person raises the limit: nothing is written on a task, which waits
where it stood. A person is told once of a day's limit that is reached.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from ..domain.mandates import DaySpending, told_mark
from ..domain.models import Project
from ..history.day_spending import day_spending
from ..history.records import RunRecords
from ..mutations.mandates import end_what_is_over
from ..notifications.policy import resolve_notification_policy
from ..store import ForemanStore

#: The project event that says so, as ``gate.cost_exceeded`` does for a task and a sprint.
DAY_LIMIT_REACHED = "gate.day_limit_reached"


class DayLimit:
    """Whether a project may start a step today."""

    def __init__(
        self, store: ForemanStore, records: RunRecords, utc_now: Callable[[], datetime] | None = None
    ) -> None:
        self.store = store
        self.records = records
        self._now = utc_now or (lambda: datetime.now(timezone.utc))

    def reached(self, project: Project) -> DaySpending | None:
        """What was spent when the day's limit is reached, and a person told; None while steps may start.

        A mandate that is over ends here, and its limit with it.
        """

        mandate = end_what_is_over(self.store, project.id, now=self._now)
        if mandate is None:
            return None
        now = self._now()
        spending = day_spending(self.store, mandate, now=now)
        if not spending.reached:
            return None
        if self.store.claim_limit_notice(mandate.id, told_mark(now, mandate.daily_limit_usd)):
            self._tell(project, spending)
        return spending

    def _tell(self, project: Project, spending: DaySpending) -> None:
        reason = spending.sentence()
        self.records.emit_project_event(
            project.id,
            DAY_LIMIT_REACHED,
            {"scope": "day", "reason": reason, "mandate_id": spending.mandate_id, **spending.as_dict()},
        )
        self.records.emit_project_event(
            project.id,
            "engine.attention_needed",
            {
                "trigger": "day_limit",
                "task_id": None,
                "reason": reason,
                "notify": resolve_notification_policy(project),
            },
        )


__all__ = ["DAY_LIMIT_REACHED", "DayLimit"]
