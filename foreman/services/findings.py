"""Reading findings, and a person's actions on them, for the API and the CLI alike (ADR-0045).

Changes go through ``foreman.mutations.findings``; this module reads them and
works out each one's state with ``foreman.domain.findings`` (through
``ForemanStore.finding_states``), so ``GET /projects/{id}/findings`` and
``foreman finding list --json`` return the same document. A list takes a
fixed number of queries, however many findings it holds.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from ..domain.errors import ForemanError
from ..domain.escapes import EscapeFacts
from ..domain.findings import (
    FINDING_STATES,
    SEVERITIES,
    STATE_WORDS,
    UNDECIDED_STATES,
    URGENT_SEVERITIES,
    Finding,
    TaskLink,
    is_finding_key,
    task_link,
)
from ..domain.models import Event, Project, Task
from ..engine.review_findings import ReviewFindings
from ..history.records import RunRecords
from ..mutations import MutationError, Mutations
from ..mutations.findings import UNSET, CollectedFindings
from ..notifications.delivery import NotificationDispatcher
from ..store import ForemanStore
from .base import Service
from .errors import ActionFailedError, InvalidRequestError, NotFoundError
from .escapes import escape_block, read_escapes, review_findings_of_task

#: Default page size of a findings list.
FINDINGS_PAGE_LIMIT = 50
_SEVERITY_ORDER = {severity: index for index, severity in enumerate(SEVERITIES)}


class FindingQueryError(ForemanError):
    """A findings read asked for something that does not exist."""


def resolve_finding(
    store: ForemanStore, ref: str, *, project_id: str | None = None
) -> Finding:
    """A finding by id or key (``FOR-F12``); raises ``NotFoundError`` or ``InvalidRequestError``.

    An id wins. A key is looked up in ``project_id`` when it is known; a key
    several projects carry is refused, naming them.
    """

    clean = (ref or "").strip()
    finding = store.get_finding(clean)
    if finding is not None:
        if project_id is not None and finding.project_id != project_id:
            raise NotFoundError(f"Finding {clean} is not in project {project_id}.")
        return finding
    matches = store.find_findings_by_key(clean, project_id=project_id) if is_finding_key(clean) else []
    if len(matches) == 1:
        return matches[0]
    if matches:
        listing = ", ".join(f"{match.project_id} ({match.id})" for match in matches)
        raise InvalidRequestError(
            f"The key {clean} is in several projects: {listing}. Give the finding's id instead."
        )
    raise NotFoundError(f"Finding not found: {clean}")


def _task_ref(
    names: dict[TaskLink, dict[str, str]], project_id: str, task_key: str | None
) -> dict[str, Any] | None:
    """A linked task as a read shows it; one that is gone is named by its key alone."""

    if not task_key:
        return None
    named = names.get((project_id, task_key))
    if named is None:
        return {"id": None, "task_key": task_key, "title": None, "status": None, "exists": False}
    return {**named, "exists": True}


def _finding_ref(finding: Finding | None, finding_id: str | None) -> dict[str, Any] | None:
    if not finding_id:
        return None
    if finding is None:
        return {"id": finding_id, "finding_key": None, "title": None}
    return {"id": finding.id, "finding_key": finding.finding_key, "title": finding.title}


def serialize_finding(
    finding: Finding,
    state: str,
    *,
    task_names: dict[TaskLink, dict[str, str]],
    findings: dict[str, Finding],
    sightings: int = 0,
    escape_facts: EscapeFacts | None = None,
) -> dict[str, Any]:
    """One finding as every surface shows it: what was reported, the decision, the state."""

    return {
        "id": finding.id,
        "project_id": finding.project_id,
        "finding_key": finding.finding_key,
        "title": finding.title,
        "detail": finding.detail,
        "severity": finding.severity,
        "evidence": finding.evidence,
        "path": finding.path,
        "source": finding.source,
        "reported_by": finding.reported_by,
        "found_at": {
            "task": _task_ref(task_names, finding.project_id, finding.found_task_key),
            "run_id": finding.found_run_id,
            "commit": finding.found_commit,
            # What a review read, when the finding is a review's: its verdict
            # is about this commit, which may not be the one that merged.
            "reviewed_commit": finding.found_commit if finding.source == "review" else None,
        },
        "came_back_from": _finding_ref(
            findings.get(finding.recurrence_of or ""), finding.recurrence_of
        ),
        "state": state,
        "state_words": STATE_WORDS[state],
        "decision": finding.decision,
        "task": _task_ref(task_names, finding.project_id, finding.task_key),
        "duplicate_of": _finding_ref(
            findings.get(finding.duplicate_of or ""), finding.duplicate_of
        ),
        "decline_reason": finding.decline_reason,
        "decided_by": finding.decided_by,
        "decided_at": finding.decided_at,
        "sightings": sightings,
        "created_at": finding.created_at,
        # The escape log (section 5): what a person said, and what is worked out.
        "escape": escape_block(finding, state, escape_facts),
    }


def _serialized(store: ForemanStore, chosen: Sequence[Finding], known: Iterable[Finding]) -> list[dict[str, Any]]:
    """Serialize ``chosen`` with the facts read once for all of them."""

    by_id = {finding.id: finding for finding in known}
    by_id.update({finding.id: finding for finding in chosen})
    states = store.finding_states(list(chosen))
    linked = {
        value
        for finding in chosen
        for value in (finding.recurrence_of, finding.duplicate_of)
        if value and value not in by_id
    }
    if linked:
        by_id.update(store.findings_by_ids(linked))
    names = store.finding_task_names(
        task_link(finding.project_id, key)
        for finding in chosen
        for key in (finding.task_key, finding.found_task_key)
    )
    sightings = store.sighting_counts(finding.id for finding in chosen)
    facts = store.escape_facts(chosen)
    return [
        serialize_finding(
            finding,
            states[finding.id],
            task_names=names,
            findings=by_id,
            sightings=sightings.get(finding.id, 0),
            escape_facts=facts.get(finding.id),
        )
        for finding in chosen
    ]


def read_findings(
    store: ForemanStore,
    project: Project,
    *,
    states: Sequence[str] | None = None,
    severities: Sequence[str] | None = None,
    only_escapes: bool = False,
    query: str | None = None,
    limit: int | None = FINDINGS_PAGE_LIMIT,
    offset: int = 0,
    brief: bool = False,
) -> dict[str, Any]:
    """One page of a project's findings, open ones first and then by severity, with each one's state.

    ``states``, ``severities`` and ``only_escapes`` keep only those; ``query``
    matches part of the title, key or path. ``counts`` is every finding of the
    project by state, ``total`` the matches before paging, and ``to_decide``
    how many of the matches wait for a person: ``first`` the S1 and S2,
    ``later`` the rest. ``brief`` leaves out each one's ``detail`` and
    ``evidence``, which are most of a page's size and no list shows.
    """

    unknown = sorted(set(states or ()) - set(FINDING_STATES))
    if unknown:
        raise FindingQueryError(
            f"state: unknown {', '.join(unknown)}; expected {', '.join(FINDING_STATES)}."
        )
    wrong = sorted({value.upper() for value in severities or ()} - set(SEVERITIES))
    if wrong:
        raise FindingQueryError(
            f"severity: unknown {', '.join(wrong)}; expected {', '.join(SEVERITIES)}."
        )
    everything = store.list_findings(project.id)
    all_states = store.finding_states(everything)
    counts = {state: 0 for state in FINDING_STATES}
    for state in all_states.values():
        counts[state] += 1
    wanted_states = set(states or ())
    wanted_severities = {value.upper() for value in severities or ()}
    needle = (query or "").strip().casefold()
    matches = [
        finding
        for finding in everything
        if (not wanted_states or all_states[finding.id] in wanted_states)
        and (not wanted_severities or finding.severity in wanted_severities)
        and (
            not needle
            or needle in finding.title.casefold()
            or needle in finding.finding_key.casefold()
            or needle in (finding.path or "").casefold()
        )
    ]
    if only_escapes:
        facts = store.escape_facts(matches)
        matches = [
            finding
            for finding in matches
            if escape_block(finding, all_states[finding.id], facts.get(finding.id))["is_escape"]
        ]
    # ADR-0045 section 6: open ones first, then by severity, newest first within each group.
    matches.sort(
        key=lambda finding: (
            0 if all_states[finding.id] in UNDECIDED_STATES else 1,
            _SEVERITY_ORDER.get(finding.severity, 99),
        )
    )
    page = matches[offset : offset + limit if limit is not None else None]
    undecided = [finding for finding in matches if all_states[finding.id] in UNDECIDED_STATES]
    first = sum(finding.severity in URGENT_SEVERITIES for finding in undecided)
    findings = _serialized(store, page, everything)
    if brief:
        for entry in findings:
            del entry["detail"], entry["evidence"]
    return {
        "project_id": project.id,
        "counts": counts,
        "to_decide": {"first": first, "later": len(undecided) - first},
        "findings": findings,
        "total": len(matches),
    }


def _event_payload(event: Event) -> dict[str, Any]:
    return {
        "id": event.id,
        "event_type": event.event_type,
        "timestamp": event.timestamp,
        "role_id": event.role_id,
        "payload": event.payload,
    }


def read_finding(store: ForemanStore, finding: Finding) -> dict[str, Any]:
    """One finding with its history: every event, its sightings, and its duplicates."""

    duplicates = store.duplicates_of(finding.id)
    (payload,) = _serialized(store, [finding], duplicates)
    events = store.list_finding_events(finding.id)
    payload["sighting_list"] = [
        {
            "timestamp": event.timestamp,
            "source": event.payload.get("source"),
            "reported_by": event.payload.get("reported_by"),
            "severity": event.payload.get("severity"),
            "title": event.payload.get("title"),
            "path": event.payload.get("path"),
            "detail": event.payload.get("detail"),
            "evidence": event.payload.get("evidence"),
            "found_task_key": event.payload.get("found_task_key"),
            "found_run_id": event.payload.get("found_run_id"),
            "found_commit": event.payload.get("found_commit"),
        }
        for event in events
        if event.event_type == "finding.sighted"
    ]
    payload["duplicates"] = [
        {"id": duplicate.id, "finding_key": duplicate.finding_key, "title": duplicate.title}
        for duplicate in duplicates
    ]
    payload["events"] = [_event_payload(event) for event in events]
    return payload


def findings_of_tasks(store: ForemanStore, tasks: Iterable[Task]) -> dict[str, list[dict[str, Any]]]:
    """The findings accepted into each task, by task id, as a task read names them.

    A finding names its task by key, never by id (a deleted task's id is free
    again for an unrelated one). Two queries for any number of tasks.
    """

    by_link = {
        (task.project_id, task.task_key): task.id for task in tasks if task.task_key
    }
    accepted = store.findings_of_tasks(by_link)
    flat = [finding for findings in accepted.values() for finding in findings]
    states = store.finding_states(flat) if flat else {}
    return {
        by_link[link]: [
            {
                "id": finding.id,
                "finding_key": finding.finding_key,
                "title": finding.title,
                "severity": finding.severity,
                "state": states[finding.id],
                "state_words": STATE_WORDS[states[finding.id]],
            }
            for finding in findings
        ]
        for link, findings in accepted.items()
    }


def findings_reported_on_tasks(
    store: ForemanStore, tasks: Iterable[Task]
) -> dict[str, list[dict[str, Any]]]:
    """Findings reported while each task ran, by task id, as a task read names them."""

    by_link = {
        (task.project_id, task.task_key): task.id for task in tasks if task.task_key
    }
    reported = store.findings_reported_on_tasks(by_link)
    said = _reported(store, [finding for findings in reported.values() for finding in findings])
    return {
        by_link[link]: [said[finding.id] for finding in findings] for link, findings in reported.items()
    }


def _reported(store: ForemanStore, findings: Sequence[Finding]) -> dict[str, dict[str, Any]]:
    """Each finding as a read of the task or the sprint it was reported in names it, by its id."""

    if not findings:
        return {}
    states = store.finding_states(findings)
    sightings = store.sighting_counts(finding.id for finding in findings)
    return {
        finding.id: {
            "id": finding.id,
            "finding_key": finding.finding_key,
            "title": finding.title,
            "severity": finding.severity,
            "state": states[finding.id],
            "state_words": STATE_WORDS[states[finding.id]],
            "source": finding.source,
            "sightings": sightings.get(finding.id, 0),
        }
        for finding in findings
    }


def retry_review_collection(
    store: ForemanStore, project: Project, task_key: str, by: Mutations
) -> dict[str, Any]:
    """A person retries collecting a merged task's review findings (ADR-0045 section 2, rule 2).

    The CLI's ``foreman finding collect`` and the API's
    ``POST /projects/{id}/findings/collect`` both come here. Refused
    (``MutationError``) for anyone but a person, a task with no merge to
    collect, and one already collected.
    """

    collector = ReviewFindings(store, RunRecords(store, NotificationDispatcher(store)))
    try:
        collected = collector.retry(project, task_key, by)
    except MutationError:
        raise
    except Exception as exc:  # noqa: BLE001 - say why, not "internal error"
        # The collecting is one transaction: nothing was written.
        raise ActionFailedError(
            f"Collecting {task_key}'s review findings failed, and nothing was changed: "
            f"{type(exc).__name__}: {exc}. Try again, or see the dashboard log."
        ) from exc
    return collected_payload(collected)


def collected_payload(collected: CollectedFindings) -> dict[str, Any]:
    """What a retried collecting made, for the API and ``--json``."""

    return {
        "task_key": collected.task_key,
        "reported": collected.reported,
        "sighted": collected.sighted,
        "retried_by": collected.retried_by,
        "task_deleted": collected.task_deleted,
        "findings": [
            {
                "finding_key": result.finding.finding_key,
                "title": result.finding.title,
                "severity": result.finding.severity,
                "sighting": result.sighting,
            }
            for result in collected.results
        ],
    }


class FindingService(Service):
    """Findings for the API: lists, one finding, reporting and a person's decisions."""

    def _finding(self, ref: str, project_id: str | None = None) -> Finding:
        return resolve_finding(self.store, ref, project_id=project_id)

    def _decided(self, finding: Finding) -> dict[str, Any]:
        fresh = self.store.get_finding(finding.id)
        assert fresh is not None
        return read_finding(self.store, fresh)

    def list_sprint_findings(self, sprint_id: str) -> dict[str, Any]:
        """The findings reported while the sprint's tasks ran, newest first, each with its state and its task's key."""

        sprint = self._require_sprint(sprint_id)
        links = {
            (task.project_id, task.task_key): task
            for task in self.store.list_tasks(sprint_id=sprint.id)
            if task.task_key
        }
        reported = self.store.findings_reported_on_tasks(links)
        found = [(finding, links[link]) for link, findings in reported.items() for finding in findings]
        found.sort(key=lambda item: (item[0].created_at, item[0].id), reverse=True)
        said = _reported(self.store, [finding for finding, _ in found])
        return {
            "findings": [
                {**said[finding.id], "task_id": task.id, "task_key": task.task_key, "reported_at": finding.created_at}
                for finding, task in found
            ]
        }

    def list_findings(
        self,
        project_id: str,
        *,
        states: Sequence[str] | None = None,
        severities: Sequence[str] | None = None,
        only_escapes: bool = False,
        query: str | None = None,
        limit: int = FINDINGS_PAGE_LIMIT,
        offset: int = 0,
        brief: bool = False,
    ) -> dict[str, Any]:
        project = self._require_project(project_id)
        try:
            payload = read_findings(
                self.store,
                project,
                states=states,
                severities=severities,
                only_escapes=only_escapes,
                query=query,
                limit=limit,
                offset=offset,
                brief=brief,
            )
        except FindingQueryError as exc:
            raise InvalidRequestError(str(exc)) from exc
        payload["can_decide"] = self._mutations().acting_as_person()
        return payload

    def get_finding(self, project_id: str, ref: str) -> dict[str, Any]:
        self._require_project(project_id)
        payload = read_finding(self.store, self._finding(ref, project_id))
        payload["can_decide"] = self._mutations().acting_as_person()
        return payload

    def report_finding(
        self,
        project_id: str,
        *,
        title: str,
        severity: str,
        detail: str | None = None,
        evidence: str | None = None,
        path: str | None = None,
        found_task: str | None = None,
        found_run_id: str | None = None,
        found_commit: str | None = None,
        requested_by: str | None = None,
        introduced_by: str | None = None,
        missed_by: str | None = None,
        missing_check: str | None = None,
    ) -> dict[str, Any]:
        """A person reports a finding; an exact repeat is a sighting on the one there.

        ``introduced_by``, ``missed_by`` and ``missing_check`` are the escape
        log's (section 5) and optional.
        """

        project = self._require_project(project_id)
        task = self._task_in(project_id, found_task) if found_task else None
        escape = {
            "introduced_by": self._task_key(project_id, introduced_by)
            if introduced_by
            else UNSET,
            "missed_by": missed_by if missed_by is not None else UNSET,
            "missing_check": missing_check if missing_check is not None else UNSET,
        }
        try:
            reported = self._mutations(requested_by).report_finding(
                project,
                title=title,
                severity=severity,
                detail=detail,
                evidence=evidence,
                path=path,
                found_task=task,
                found_run_id=found_run_id,
                found_commit=found_commit,
                **escape,
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        payload = {
            "sighting": reported.sighting,
            "came_back_from": reported.came_back.finding_key if reported.came_back else None,
            "finding": self._decided(reported.finding),
        }
        if reported.finding.introduced_by:
            payload["reviews_of_introducing_task"] = review_findings_of_task(
                self.store, project_id, reported.finding.introduced_by
            )
        return payload

    def accept_findings(
        self,
        project_id: str,
        *,
        findings: Sequence[str],
        title: str | None = None,
        labels: Sequence[str] | None = None,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        self._require_project(project_id)
        if not findings:
            raise InvalidRequestError("'findings' must name at least one finding.", field="findings")
        chosen = [self._finding(ref, project_id) for ref in findings]
        try:
            accepted = self._mutations(requested_by).accept_findings(
                chosen, title=title, labels=list(labels or []) or None
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {
            "task": {
                "id": accepted.task.id,
                "task_key": accepted.task.task_key,
                "title": accepted.task.title,
                "status": accepted.task.status,
            },
            "findings": [self._decided(finding) for finding in accepted.findings],
            "notes": list(accepted.notes),
        }

    # ── the escape log (ADR-0045 section 5) ──────────────────────────────

    def escapes(self, project_id: str) -> dict[str, Any]:
        return read_escapes(self.store, self._require_project(project_id))

    def set_escape(
        self,
        project_id: str,
        ref: str,
        *,
        introduced_by: str | None = None,
        missed_by: str | None = None,
        missing_check: str | None = None,
        clear: Sequence[str] = (),
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """A person sets what let a defect through; ``clear`` names fields to empty.

        The answer carries every finding of every review of the task named,
        so the person can see whether one already caught the defect.
        """

        self._require_project(project_id)
        finding = self._finding(ref, project_id)
        values: dict[str, object] = {
            "introduced_by": UNSET,
            "missed_by": UNSET,
            "missing_check": UNSET,
        }
        if introduced_by is not None:
            values["introduced_by"] = self._task_key(project_id, introduced_by)
        if missed_by is not None:
            values["missed_by"] = missed_by
        if missing_check is not None:
            values["missing_check"] = missing_check
        for name in clear:
            if name not in values:
                raise InvalidRequestError(
                    f"Cannot clear {name!r}; expected introduced_by, missed_by or missing_check.",
                    field="clear",
                )
            values[name] = None
        try:
            done = self._mutations(requested_by).set_escape(finding, **values)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        payload = self._decided(finding)
        payload["notes"] = list(done.notes)
        if finding.introduced_by:
            payload["reviews_of_introducing_task"] = review_findings_of_task(
                self.store, project_id, finding.introduced_by
            )
        return payload

    def record_check_added(
        self,
        project_id: str,
        ref: str,
        *,
        path: str | None = None,
        task: str | None = None,
        note: str | None = None,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """A person records the check as added: verified (path and task) or by their word (note)."""

        self._require_project(project_id)
        finding = self._finding(ref, project_id)
        task_key = self._task_key(project_id, task) if task else None
        try:
            self._mutations(requested_by).record_check_added(
                finding, path=path, task_key=task_key, note=note
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self._decided(finding)

    def clear_check_added(
        self, project_id: str, ref: str, *, requested_by: str | None = None
    ) -> dict[str, Any]:
        self._require_project(project_id)
        finding = self._finding(ref, project_id)
        try:
            self._mutations(requested_by).clear_check_added(finding)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self._decided(finding)

    def task_reviews(self, project_id: str, task: str) -> dict[str, Any]:
        """Every finding of every review of a task, to see whether one caught a defect."""

        self._require_project(project_id)
        return review_findings_of_task(self.store, project_id, self._task_key(project_id, task))

    def _task_key(self, project_id: str, ref: str) -> str:
        """A task of the project by id or key, as its key; a deleted task's key with merges kept is accepted."""

        text = (ref or "").strip()
        try:
            return self._task_in(project_id, text).task_key
        except NotFoundError:
            if text and self.store.has_task_merges(project_id, text):
                return text
            raise

    def decline_finding(
        self, project_id: str, ref: str, *, reason: str, requested_by: str | None = None
    ) -> dict[str, Any]:
        finding = self._finding(ref, project_id)
        try:
            self._mutations(requested_by).decline_finding(finding, reason)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self._decided(finding)

    def mark_duplicate(
        self, project_id: str, ref: str, *, of: str, requested_by: str | None = None
    ) -> dict[str, Any]:
        finding = self._finding(ref, project_id)
        original = self._finding(of, project_id)
        try:
            self._mutations(requested_by).mark_duplicate(finding, original)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self._decided(finding)

    def correct_severity(
        self, project_id: str, ref: str, *, severity: str, requested_by: str | None = None
    ) -> dict[str, Any]:
        finding = self._finding(ref, project_id)
        try:
            self._mutations(requested_by).correct_severity(finding, severity)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self._decided(finding)

    def undo_decision(
        self, project_id: str, ref: str, *, requested_by: str | None = None
    ) -> dict[str, Any]:
        finding = self._finding(ref, project_id)
        try:
            self._mutations(requested_by).undo_finding_decision(finding)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self._decided(finding)

    def collect_review_findings(
        self, project_id: str, *, task: str, requested_by: str | None = None
    ) -> dict[str, Any]:
        """A person retries collecting a merged task's review findings, once."""

        project = self._require_project(project_id)
        try:
            found = self._task_in(project_id, task)
            task_key = found.task_key
        except NotFoundError:
            # A collection's row outlives its task: a deleted task's key is
            # accepted when a row exists for it.
            if self.store.review_collection(project_id, task.strip()) is None:
                raise
            task_key = task.strip()
        try:
            return retry_review_collection(
                self.store, project, task_key, self._mutations(requested_by)
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc

    def _task_in(self, project_id: str, ref: str) -> Task:
        """A task of this project by id or key."""

        task = self.store.get_task(ref)
        if task is None:
            matches = self.store.find_tasks_by_key(ref, project_id=project_id)
            task = matches[0] if matches else None
        if task is None:
            raise NotFoundError(f"Task not found: {ref}")
        if task.project_id != project_id:
            raise InvalidRequestError(f"Task {ref} does not belong to this project.")
        return task
