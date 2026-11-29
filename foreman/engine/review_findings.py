"""Collecting a review's small findings when its task merges (ADR-0045 section 2).

The merge event itself leaves a waiting ``review_collections`` row (a trigger
writes it in the event's transaction, once per task). Right after the merge
step, the engine collects it; a restart in between leaves the row waiting,
and the next start collects it. Collecting and recording that it was done are
one transaction, so neither path repeats it. A failure is recorded on the
row and as an event of the merge's run, and never touches the merge.
"""

from __future__ import annotations

import logging

from ..domain.models import Project, Run
from ..history.records import RunRecords
from ..mutations import Mutations
from ..mutations.findings import CollectedFindings
from ..store import ForemanStore

_LOGGER = logging.getLogger(__name__)

#: The events a collecting leaves on the merge's run.
COLLECTED_EVENT = "engine.review_findings_collected"
FAILED_EVENT = "engine.review_findings_failed"

#: Who collects: the engine, as the merge step.
COLLECTOR_ROLE = "_builtin:merge"


class ReviewFindings:
    """Collects the review findings of a project's merged tasks."""

    def __init__(self, store: ForemanStore, records: RunRecords) -> None:
        self.store = store
        self.records = records

    def collect(self, project: Project, task_key: str | None) -> CollectedFindings | None:
        """Collect one task's review findings, if its merge waits for it. Never raises."""

        if not task_key:
            return None
        collection = self.store.review_collection(project.id, task_key)
        if collection is None or not collection.waiting:
            return None
        run = self._merge_run(collection.merge_event_id)
        try:
            collected = self._mutations().collect_review_findings(project, task_key)
        except Exception as exc:  # noqa: BLE001 - a failure never touches the merge
            _LOGGER.exception("Could not collect the review findings of %s", task_key)
            self._record_failure(project, task_key, run, f"{type(exc).__name__}: {exc}")
            return None
        if collected is not None and run is not None:
            self.records.emit_event(
                run,
                COLLECTED_EVENT,
                {
                    "task_key": task_key,
                    "count": len(collected.results),
                    "reported": collected.reported,
                    "sighted": collected.sighted,
                    "findings": [result.finding.finding_key for result in collected.results],
                },
            )
        return collected

    def collect_waiting(self, project: Project) -> list[CollectedFindings]:
        """Collect every merge of the project still waiting (after a restart). Never raises."""

        try:
            waiting = self.store.waiting_review_collections(project.id)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not read the review findings waiting in %s", project.id)
            return []
        collected: list[CollectedFindings] = []
        for collection in waiting:
            result = self.collect(project, collection.task_key)
            if result is not None:
                collected.append(result)
        return collected

    def _mutations(self) -> Mutations:
        return Mutations(self.store, via="engine", actor="engine", role=COLLECTOR_ROLE)

    def _merge_run(self, merge_event_id: str) -> Run | None:
        event = self.store.get_event(merge_event_id)
        return self.store.get_run(event.run_id) if event is not None and event.run_id else None

    def _record_failure(self, project: Project, task_key: str, run: Run | None, error: str) -> None:
        try:
            self._mutations().record_review_collection_failed(project, task_key, error)
            if run is not None:
                self.records.emit_event(run, FAILED_EVENT, {"task_key": task_key, "error": error})
        except Exception:  # noqa: BLE001 - left waiting: the next start tries again
            _LOGGER.exception("Could not record that collecting %s's review findings failed", task_key)
