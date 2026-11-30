"""Collecting a review's small findings when its task merges (ADR-0045 section 2).

The merge event itself leaves a waiting ``review_collections`` row (a trigger
writes it in the event's transaction, once per task). Right after the merge
step, the engine collects it; a restart in between leaves the row waiting,
and the next start collects it, before retention runs. The findings, the
record that they were collected and the Activity line are one transaction,
so neither path repeats it or loses its line.

Nothing in collecting reaches the merge (rule 1): every read and write is
guarded, at the merge step and at a start, where one task's error never
stops another's. A failure is recorded on the row with its Activity line,
in one transaction; when even that fails, the row stays waiting. A person
retries a failed or waiting collecting (``retry``, rule 2).
"""

from __future__ import annotations

import logging

from ..domain.findings import ReviewCollection
from ..domain.models import Event, Project, Run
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

#: The longest error kept on the row and in the Activity line.
_ERROR_LIMIT = 2_000


def retry_command(task_key: str, project_id: str) -> str:
    """The command a person runs to retry collecting a task's review findings.

    A task's key is its project's: another project may have the same one, so
    the command names the project.
    """

    return f"foreman finding collect {task_key} --project {project_id}"


class ReviewFindings:
    """Collects the review findings of a project's merged tasks."""

    def __init__(self, store: ForemanStore, records: RunRecords) -> None:
        self.store = store
        self.records = records

    def collect(self, project: Project, task_key: str | None) -> CollectedFindings | None:
        """Collect one task's review findings, if its merge waits for it. Never raises an ``Exception``.

        A failure before the collecting committed is recorded as one; what
        happens after it committed (announcing its line) is only logged, so
        findings that were committed are never recorded as a failure.
        """

        if not task_key:
            return None
        try:
            collected = self._mutations().collect_review_findings(
                project, task_key, activity=self._collected_line
            )
        except Exception as exc:  # noqa: BLE001 - a failure never touches the merge
            _LOGGER.exception("Could not collect the review findings of %s", task_key)
            self._record_failure(project, task_key, f"{type(exc).__name__}: {exc}")
            return None
        if collected is not None:
            self._announce(collected.activity)
        return collected

    def collect_waiting(self, project: Project) -> list[CollectedFindings]:
        """Collect every merge of the project still waiting (after a restart). Never raises an ``Exception``."""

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

    def retry(self, project: Project, task_key: str, by: Mutations) -> CollectedFindings:
        """A person retries collecting a task's review findings (rule 2).

        ``by`` is the person's mutations; anyone else is refused, and so is a
        task with nothing to collect or already collected (``MutationError``).
        The findings, the record with who retried and the Activity line are
        one transaction.
        """

        collected = by.collect_review_findings(
            project, task_key, activity=self._collected_line, retry=True
        )
        assert collected is not None
        self._announce(collected.activity)
        return collected

    # ── the Activity lines ───────────────────────────────────────────────

    def _collected_line(
        self, collection: ReviewCollection, collected: CollectedFindings
    ) -> Event | None:
        """The line a collecting leaves on the merge's run; none for an empty one by the engine."""

        if not collected.results and collected.retried_by is None:
            return None
        run = self._merge_run(collection)
        if run is None:
            return None
        payload: dict[str, object] = {
            "task_key": collection.task_key,
            "count": len(collected.results),
            "reported": collected.reported,
            "sighted": collected.sighted,
            "findings": [result.finding.finding_key for result in collected.results],
        }
        if collected.retried_by is not None:
            payload["retried_by"] = collected.retried_by
        return self.records.run_event(run, COLLECTED_EVENT, payload, role_id=COLLECTOR_ROLE)

    def _failed_line(self, collection: ReviewCollection, error: str) -> Event | None:
        run = self._merge_run(collection)
        if run is None:
            return None
        return self.records.run_event(
            run,
            FAILED_EVENT,
            {
                "task_key": collection.task_key,
                "error": error,
                "retry": retry_command(collection.task_key, collection.project_id),
            },
            role_id=COLLECTOR_ROLE,
        )

    def _merge_run(self, collection: ReviewCollection) -> Run | None:
        """The run of the merge, by its event, or the task's last merge run once the event is pruned."""

        event = self.store.get_event(collection.merge_event_id)
        if event is not None and event.run_id:
            run = self.store.get_run(event.run_id)
            if run is not None:
                return run
        task = self.store.task_by_key(collection.project_id, collection.task_key)
        if task is None:
            return None
        merges = [
            run
            for run in self.store.list_runs(task_id=task.id)
            if run.role_id == COLLECTOR_ROLE and run.outcome == "success"
        ]
        return merges[-1] if merges else None

    # ── shared ───────────────────────────────────────────────────────────

    def _mutations(self) -> Mutations:
        return Mutations(self.store, via="engine", actor="engine", role=COLLECTOR_ROLE)

    def _record_failure(self, project: Project, task_key: str, error: str) -> None:
        error = error[:_ERROR_LIMIT]
        try:
            event = self._mutations().record_review_collection_failed(
                project,
                task_key,
                error,
                activity=lambda collection: self._failed_line(collection, error),
            )
        except Exception:  # noqa: BLE001 - left waiting: the next start tries again
            _LOGGER.exception("Could not record that collecting %s's review findings failed", task_key)
            return
        self._announce(event)

    def _announce(self, event: Event | None) -> None:
        """Log and notify a committed line; an error here changes nothing that was recorded."""

        if event is None:
            return
        try:
            self.records.announce(event)
        except Exception:  # noqa: BLE001 - the line is saved; only its log or notice is lost
            _LOGGER.exception("Could not announce event %s", event.id)
