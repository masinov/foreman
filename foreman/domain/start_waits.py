"""Why a task that could start does not, as the selector recorded it (ADR-0053 decision 6).

Each time the engine chooses what to start it records, for every task of the
active sprint it passed over, the reason (``engine/selection.py``'s
``SkipReason``) and the tasks it waits for, in ``task_start_waits``. The
record changes only when the reason does, so ``since`` is when the task began
to wait for it. ``foreman board`` and the API read it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: Every reason a task that could start is passed over.
START_WAIT_REASONS: tuple[str, ...] = (
    "places_taken",
    "depends_on",
    "overlaps",
    "alone",
    "queue_held",
    "new_code",
)

#: The engine starts nothing: it waits for the tasks named to end, and then
#: restarts onto newer code (ADR-0058). True only while that engine runs.
NEW_CODE = "new_code"


@dataclass(frozen=True, slots=True)
class StartWait:
    """One task passed over by the selector, and why."""

    task_id: str
    project_id: str
    reason: str
    #: The ids of the tasks it waits for.
    waits_for: tuple[str, ...] = ()
    #: For ``overlaps``: the expected paths the two plans meet on.
    paths: tuple[str, ...] = ()
    #: When it began to wait for this reason.
    since: str | None = None

    def same_as(self, other: "StartWait | None") -> bool:
        """True when ``other`` records the same reason and the same tasks."""

        return (
            other is not None
            and other.reason == self.reason
            and other.waits_for == self.waits_for
            and other.paths == self.paths
        )


def start_wait_words(wait: StartWait, name: Callable[[str], str]) -> str:
    """The reason in words, each task named by ``name`` (its key)."""

    named = ", ".join(name(task_id) for task_id in wait.waits_for)
    if wait.reason == "places_taken":
        return f"every place is taken ({named})" if named else "every place is taken"
    if wait.reason == "depends_on":
        return f"depends on {named}, not done, or is in a dependency chain with it"
    if wait.reason == "overlaps":
        paths = ", ".join(wait.paths)
        return f"its expected files overlap those of {named}" + (f" ({paths})" if paths else "")
    if wait.reason == "alone":
        return f"runs alone, or beside a task that runs alone: {named}"
    if wait.reason == "queue_held":
        return f"the project's queue is held by {named}"
    if wait.reason == NEW_CODE:
        ends = f"{named} {'ends' if len(wait.waits_for) == 1 else 'end'} and it restarts"
        return f"the engine starts nothing more until {ends if named else 'it restarts'} onto new code"
    return wait.reason


def start_wait_payload(wait: StartWait, name: Callable[[str], str]) -> dict[str, object]:
    """A wait as the API and ``foreman board --json`` carry it."""

    return {
        "reason": wait.reason,
        "waits_for": [name(task_id) for task_id in wait.waits_for],
        "waits_for_ids": list(wait.waits_for),
        "paths": list(wait.paths),
        "since": wait.since,
        "words": start_wait_words(wait, name),
    }


def as_tuple(values: Sequence[str] | None) -> tuple[str, ...]:
    return tuple(str(value) for value in values or ())


__all__ = [
    "NEW_CODE",
    "START_WAIT_REASONS",
    "StartWait",
    "as_tuple",
    "start_wait_payload",
    "start_wait_words",
]
