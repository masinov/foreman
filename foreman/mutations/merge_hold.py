"""A sprint's commit in the integration worktree holds the project's merge (ADR-0051 decision 4).

The merge step works in the integration worktree while it holds the
project's ``merge`` resource. The checkpoint, the changelog and the copies
of a sprint are committed in the same tree (``mutations/checkpoint.py``), so
each writing takes the same resource first and waits its turn for it, behind
the merges that asked before.

The holder is the writing itself, with an id of its own
(``sprint_writer_id``), not the sprint's workflow instance: a check of the
sprint, or a second writing of it, may run at the same time, and a hold taken
for an owner ends the holds that owner had.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import logging
import time

from ..domain.errors import ForemanError
from ..domain.leases import generate_lease_token
from ..domain.models import Project, Sprint
from ..domain.resources import (
    MERGE_RESOURCE,
    RESOURCE_LEASE_SECONDS,
    RESOURCE_WAIT_EVENT,
    RESOURCE_WAITED_EVENT,
    ResourceTake,
    merge_resource_id,
    sprint_writer_id,
)
from ..history.holders import holder_words
from ..history.records import RunRecords
from ..store import ForemanStore

_LOGGER = logging.getLogger("foreman.merge_hold")

#: How long a writing waits for its turn: past the lease of a killed engine's
#: merge (``RESOURCE_LEASE_SECONDS``), so what a dead holder left never fails it.
MERGE_WAIT_SECONDS = 2 * RESOURCE_LEASE_SECONDS
#: How often it asks again.
MERGE_POLL_SECONDS = 0.5


class MergeNotHeld(ForemanError):
    """The project's merge could not be taken, or was lost: nothing was written."""


class MergeHold:
    """One writing's hold of its project's merge."""

    def __init__(self, store: ForemanStore, writer: str, token: str) -> None:
        self._store = store
        self._writer = writer
        self._token = token

    def renew(self) -> bool:
        """Hold it for a whole lease from now; False when it lapsed."""

        return (
            self._store.renew_resource_leases(
                task_id=self._writer, holder_id=self._writer, lease_token=self._token
            )
            > 0
        )

    def require(self) -> None:
        """Renew it before the tree is written; refused when it lapsed, for the tree may be a merge's now."""

        if not self.renew():
            raise MergeNotHeld(
                "The hold of the project's merge lapsed before the commit was made; nothing was written."
            )


@contextmanager
def merge_held(
    store: ForemanStore, records: RunRecords, project: Project, sprint: Sprint, what: str
) -> Iterator[MergeHold]:
    """Hold the project's merge while ``what`` of the sprint is written, waiting its turn first.

    A wait, and how long it was, are the sprint's events, as a step's are the
    task's. Raises :class:`MergeNotHeld` when its turn does not come within
    ``MERGE_WAIT_SECONDS``. Never inside a transaction: the wait would keep it
    open, and the merge that holds the resource could not give it back.
    """

    if store._connection._atomic:
        raise RuntimeError("The project's merge is not waited for inside a transaction.")
    writer, token = sprint_writer_id(sprint.id), generate_lease_token()
    try:
        _take(store, records, project, sprint, what, writer, token)
        yield MergeHold(store, writer, token)
    finally:
        try:
            store.leave_resource_wait(writer)
            store.release_resource_leases(task_id=writer, holder_id=writer, lease_token=token)
        except Exception:  # noqa: BLE001 - what was written, or its own error, stands; the hold lapses
            _LOGGER.exception("The merge of project %s was not given back; its lease lapses", project.id)


def _take(
    store: ForemanStore,
    records: RunRecords,
    project: Project,
    sprint: Sprint,
    what: str,
    writer: str,
    token: str,
) -> None:
    started = time.monotonic()
    waited = False
    while True:
        take = store.take_resources(
            project_id=project.id,
            task_id=writer,
            step=what,
            holder_id=writer,
            lease_token=token,
            needs=(MERGE_RESOURCE,),
            plans=((merge_resource_id(project.id),),),
        )
        if take.missing:
            raise MergeNotHeld(f"Project {project.id} has no {MERGE_RESOURCE} resource to hold.")
        seconds = round(time.monotonic() - started, 1)
        common = {"sprint_id": sprint.id, "step": what, "needs": [MERGE_RESOURCE]}
        if take.ready:
            if waited:
                reason = f"The commit of the {what} took the project's merge after waiting {seconds}s."
                records.emit_sprint_event(
                    sprint, RESOURCE_WAITED_EVENT, {**common, "longest_seconds": seconds, "reason": reason}
                )
            return
        if not waited:
            waited = True
            reason = f"The commit of the {what} waits for the project's merge: {_why(store, take, project)}."
            records.emit_sprint_event(sprint, RESOURCE_WAIT_EVENT, {**common, "reason": reason})
        if seconds >= MERGE_WAIT_SECONDS:
            raise MergeNotHeld(
                f"The project's merge did not come free in {seconds:.0f}s ({_why(store, take, project)}); "
                "nothing was written."
            )
        time.sleep(MERGE_POLL_SECONDS)


def _why(store: ForemanStore, take: ResourceTake, project: Project) -> str:
    """"it is held by FOR-40", or that others asked first."""

    holders = [lease for leases in take.holders.values() for lease in leases]
    if holders:
        return "it is held by " + ", ".join(holder_words(store, lease, project.id) for lease in holders)
    return "others that asked first still wait for it"


__all__ = ["MERGE_POLL_SECONDS", "MERGE_WAIT_SECONDS", "MergeHold", "MergeNotHeld", "merge_held"]
