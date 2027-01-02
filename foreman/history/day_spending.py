"""What a project spent today, against the limit of the mandate that runs (ADR manager-in-charge).

Today begins at midnight of the server's time. What is counted is what the
project's runs cost (one that ends today, whenever it began) and what the
manager's own turns cost. A limit per task and per sprint is another matter
(``engine/workflow_runner/checks.py``).
"""

from __future__ import annotations

from datetime import datetime

from typing import Any

from ..domain.mandates import DaySpending, Mandate, start_of_day, start_of_next_day
from ..store import ForemanStore


def day_spending(store: ForemanStore, mandate: Mandate, *, now: datetime) -> DaySpending:
    """What the mandate's project spent since midnight, and the limit."""

    since = start_of_day(now).isoformat()
    projects = [mandate.project_id]
    return DaySpending(
        mandate_id=mandate.id,
        limit_usd=mandate.daily_limit_usd,
        runs_usd=store.spend_since(since, projects=projects),
        manager_usd=store.manager_spend_since(since, projects=projects),
        since=since,
        until=start_of_next_day(now).isoformat(),
    )


def spent_today(store: ForemanStore, project_id: str, *, now: datetime) -> dict[str, Any] | None:
    """What a surface says while the day's limit keeps the project from starting a step, or None.

    Of the mandate as it is stored: one whose time came is ended by the engine, and its limit with it.
    """

    mandate = store.running_mandate(project_id)
    if mandate is None or (
        mandate.until_at is not None and datetime.fromisoformat(mandate.until_at.replace("Z", "+00:00")) <= now
    ):
        return None
    spending = day_spending(store, mandate, now=now)
    return spending.as_dict() if spending.reached else None


__all__ = ["day_spending", "spent_today"]
