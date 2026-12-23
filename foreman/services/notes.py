"""Reading notes, writing one, and a person's decisions, for the API and the CLI alike (ADR-0053 decision 7).

Notes are written and decided by ``foreman.mutations.notes``; this module
reads a project's own and works out each one's state as it is now (a note
whose date passed or whose finding is no longer open has ended), so
``GET /projects/{id}/notes`` and ``foreman note list --json`` return the
same document. What a *step* may be shown is not read here: that is
``foreman.engine.step_notes.notes_for_step``, alone.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from typing import Any

from ..domain.findings import BEING_FIXED, OPEN, OPEN_AGAIN
from ..domain.models import Project
from ..domain.notes import (
    ABOUT_KINDS,
    ABOUT_RESOURCE,
    ABOUT_WORKER,
    DECISION_WORDS,
    ENDED,
    NOTE_STATES,
    REPORTED,
    REPORTED_WRONG,
    STATE_WORDS,
    Note,
    NoteDecision,
    NoteError,
    is_note_key,
    note_state,
    split_about,
)
from ..mutations import MutationError, authority
from ..store import ForemanStore
from .base import Service
from .errors import InvalidRequestError, NotFoundError
from .findings import read_finding

_FINDING_STILL_OPEN = frozenset({OPEN, OPEN_AGAIN, BEING_FIXED})

#: The states a person is asked to look at, first in a list: a note reported
#: wrong, then one an agent reported that nobody has decided.
WAITING_FOR_A_PERSON: tuple[str, ...] = (REPORTED_WRONG, REPORTED)


def resolve_note(store: ForemanStore, ref: str, *, project_id: str | None = None) -> Note:
    """A note by id or key (``FOR-N3``); raises ``NotFoundError`` or ``InvalidRequestError``."""

    clean = (ref or "").strip()
    note = store.get_note(clean)
    if note is not None:
        if project_id is not None and note.project_id != project_id:
            raise NotFoundError(f"Note {clean} is not in project {project_id}.")
        return note
    matches = store.find_notes_by_key(clean, project_id=project_id) if is_note_key(clean) else []
    if len(matches) == 1:
        return matches[0]
    if matches:
        listing = ", ".join(f"{match.project_id} ({match.id})" for match in matches)
        raise InvalidRequestError(
            f"The key {clean} is in several projects: {listing}. Give the note's id instead."
        )
    raise NotFoundError(f"Note not found: {clean}")


def resolve_about(store: ForemanStore, project: Project, about: str | None) -> tuple[str, str | None]:
    """What a person's note is about, from ``project``, ``worker:<name>``, ``resource:<name>`` or ``backend:<name>``.

    A resource is the project's own of that name, else the server's the
    project names.
    """

    from ..definitions.roles import BACKENDS

    try:
        kind, name = split_about(about or "project")
    except NoteError as exc:
        raise InvalidRequestError(str(exc)) from exc
    if kind == "project":
        if name:
            raise InvalidRequestError("A note about the project names nothing else: write `project`.")
        return kind, None
    if not name:
        raise InvalidRequestError(f"Say which {kind}: {kind}:<name>.")
    if kind == "backend":
        if name not in BACKENDS:
            raise InvalidRequestError(
                f"{name!r} is not a backend (expected one of: {', '.join(BACKENDS)})."
            )
        return kind, name
    if kind == ABOUT_WORKER:
        worker = store.get_worker_by_name(name.strip().lower())
        if worker is None or worker.is_revoked:
            raise NotFoundError(f"There is no worker named {name}.")
        return kind, worker.id
    cleaned = name.strip().lower()
    resource = store.find_resource(cleaned, project_id=project.id) or next(
        (r for r in store.server_resources_of_project(project.id) if r.name == cleaned), None
    )
    if resource is None:
        raise NotFoundError(f"There is no resource named {cleaned} for project {project.id}.")
    return ABOUT_RESOURCE, resource.id


def _serialize_about(store: ForemanStore, note: Note) -> dict[str, Any]:
    """What a note is about, by id and by name; a worker's resource also names its worker.

    The name is None once the worker or the resource is no longer there. Two
    workers may each have a resource of one name, so the name alone does not
    say which (``worker_name``, None for any other subject).
    """

    name, worker_name = note.about_id, None
    if note.about_kind == ABOUT_WORKER and note.about_id:
        worker = store.get_worker(note.about_id)
        name = worker.name if worker is not None else None
    elif note.about_kind == ABOUT_RESOURCE and note.about_id:
        resource = store.get_resource(note.about_id)
        name = resource.name if resource is not None else None
        if resource is not None and resource.worker_id:
            worker = store.get_worker(resource.worker_id)
            worker_name = worker.name if worker is not None else None
    return {"kind": note.about_kind, "id": note.about_id, "name": name, "worker_name": worker_name}


def _task_id(store: ForemanStore, note: Note) -> str | None:
    """The task that wrote it, by id, for a link; None for a person's, or a task no longer there."""

    if not note.task_key:
        return None
    found = store.find_tasks_by_key(note.task_key, project_id=note.project_id)
    return found[0].id if len(found) == 1 else None


def _states_now(
    store: ForemanStore, notes: Sequence[Note], now: datetime
) -> dict[str, str]:
    tied = [note.finding_id for note in notes if note.finding_id]
    findings = store.findings_by_ids(tied) if tied else {}
    states = store.finding_states(list(findings.values())) if findings else {}
    return {
        note.id: note_state(
            note,
            now=now,
            finding_open=(states.get(note.finding_id) in _FINDING_STILL_OPEN)
            if note.finding_id
            else None,
        )
        for note in notes
    }


def waiting_notes(
    store: ForemanStore, project_ids: Iterable[str], *, now: datetime
) -> dict[str, tuple[str, int]]:
    """By project, the notes that wait for a person: when the newest began to, and how many.

    The same notes ``read_notes`` counts as ``waiting_for_a_person``: one whose
    date passed or whose finding closed has ended and waits for nobody.
    """

    notes = store.list_notes_for_projects(project_ids, states=WAITING_FOR_A_PERSON)
    worked = _states_now(store, notes, now)
    waiting: dict[str, tuple[str, int]] = {}
    for note in notes:
        if worked[note.id] not in WAITING_FOR_A_PERSON:
            continue
        newest, number = waiting.get(note.project_id, ("", 0))
        waiting[note.project_id] = (max(newest, note.wrong_at or note.created_at), number + 1)
    return waiting


def _serialize_decision(decision: NoteDecision) -> dict[str, Any]:
    return {
        "id": decision.id,
        "kind": decision.kind,
        "kind_words": DECISION_WORDS.get(decision.kind, decision.kind),
        "actor": decision.actor,
        "via": decision.via,
        "reason": decision.reason,
        "detail": dict(decision.detail),
        "at": decision.at,
    }


def serialize_note(
    store: ForemanStore,
    note: Note,
    state: str,
    *,
    given_to: dict[str, Any] | None = None,
    decisions: Sequence[NoteDecision] | None = None,
) -> dict[str, Any]:
    """One note as every surface shows it."""

    finding = store.get_finding(note.finding_id) if note.finding_id else None
    ended_info: dict[str, Any] | None = None
    if state == ENDED:
        ended_info = {
            "at": note.ended_at or note.ends_at,
            "reason": note.ended_reason
            or (
                f"date passed ({note.ends_at})"
                if note.ends_at
                else (f"finding {finding.finding_key} closed" if finding is not None else "ended")
            ),
        }
    payload: dict[str, Any] = {
        "id": note.id,
        "project_id": note.project_id,
        "note_key": note.note_key,
        "text": note.text,
        "about": _serialize_about(store, note),
        "written_by": {
            "kind": note.author_kind,
            "run_id": note.run_id,
            "role_id": note.role_id,
            "task_key": note.task_key,
            "task_id": _task_id(store, note),
            "person": note.person,
            "words": note.written_by,
        },
        "state": state,
        "state_words": STATE_WORDS[state],
        "recorded_state": note.state,
        "waiting_for_a_person": state in WAITING_FOR_A_PERSON,
        "reasons": list(note.reasons),
        "finding": (
            {"id": finding.id, "finding_key": finding.finding_key, "title": finding.title}
            if finding is not None
            else None
        ),
        "ends_at": note.ends_at,
        "kept_by": note.kept_by,
        "kept_at": note.kept_at,
        "kept_for": list(note.kept_for),
        "kept_for_all": note.kept_for_all,
        "discarded": (
            {
                "reason": note.discard_reason,
                "by": note.discarded_by,
                "at": note.discarded_at,
            }
            if note.discarded_at
            else None
        ),
        "ended": ended_info,
        "reported_wrong": (
            {
                "reason": note.wrong_reason,
                "run_id": note.wrong_run_id,
                "role_id": note.wrong_role_id,
                "at": note.wrong_at,
            }
            if note.wrong_at
            else None
        ),
        "given_to": given_to if given_to is not None else {"count": 0, "last": None},
        "created_at": note.created_at,
        "updated_at": note.updated_at,
    }
    if decisions is not None:
        payload["history"] = [_serialize_decision(decision) for decision in decisions]
    return payload


def read_notes(
    store: ForemanStore,
    project: Project,
    *,
    states: Iterable[str] = (),
    about: Iterable[str] = (),
    to_decide: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """A project's own notes: those waiting for a person first (reported wrong, then reported), then the rest, newest first."""

    wanted_states = [s for s in states if s]
    if to_decide and wanted_states:
        raise InvalidRequestError("Give either --to-decide / to_decide or --state / state, not both.")
    if to_decide:
        wanted_states = list(WAITING_FOR_A_PERSON)
    unknown = [s for s in wanted_states if s not in NOTE_STATES]
    if unknown:
        raise InvalidRequestError(
            f"Unknown note state {unknown[0]!r}; expected one of: {', '.join(NOTE_STATES)}."
        )
    wanted_about = [a for a in about if a]
    unknown = [a for a in wanted_about if a not in ABOUT_KINDS]
    if unknown:
        raise InvalidRequestError(
            f"Unknown subject {unknown[0]!r}; expected one of: {', '.join(ABOUT_KINDS)}."
        )
    notes = store.list_notes(project.id)
    worked = _states_now(store, notes, now or datetime.now(timezone.utc))
    picked = [
        note
        for note in notes
        if (not wanted_states or worked[note.id] in wanted_states)
        and (not wanted_about or note.about_kind in wanted_about)
    ]
    order = {state: index for index, state in enumerate(WAITING_FOR_A_PERSON)}
    picked.sort(key=lambda note: order.get(worked[note.id], len(order)))
    given = store.note_given_summary([note.id for note in picked])
    return {
        "project_id": project.id,
        "notes": [
            serialize_note(store, note, worked[note.id], given_to=given.get(note.id))
            for note in picked
        ],
        "waiting_for_a_person": sum(1 for note in notes if worked[note.id] in WAITING_FOR_A_PERSON),
    }


def read_note(store: ForemanStore, note: Note, *, now: datetime | None = None) -> dict[str, Any]:
    """One note with its current state, delivery summary and full decision history."""

    state = _states_now(store, [note], now or datetime.now(timezone.utc))[note.id]
    given = store.note_given_summary([note.id])
    decisions = store.list_note_decisions(note.id)
    return serialize_note(store, note, state, given_to=given.get(note.id), decisions=decisions)


class NoteService(Service):
    """Notes for the API: a project's list, one note, writing one, and a person's decisions."""

    def list_notes(
        self,
        project_id: str,
        *,
        states: Sequence[str] = (),
        about: Sequence[str] = (),
        to_decide: bool = False,
    ) -> dict[str, Any]:
        project = self._require_project(project_id)
        payload = read_notes(
            self.store, project, states=states, about=about, to_decide=to_decide, now=self._now()
        )
        payload["can_decide"] = self._can_decide(project_id)
        return payload

    def _can_decide(self, project_id: str) -> bool:
        """Whether the reader may keep, fix or discard a note of the project: what the mutations ask."""

        if not self._mutations().acting_as_person():
            return False
        return self.person is None or authority.allows(self._role_in(project_id), authority.MEMBER)

    def get_note(self, project_id: str, ref: str) -> dict[str, Any]:
        self._require_project(project_id)
        return read_note(self.store, resolve_note(self.store, ref, project_id=project_id), now=self._now())

    def add_note(
        self,
        project_id: str,
        *,
        text: str,
        about: str | None = None,
        until: str | None = None,
        kept_for: Sequence[str] = (),
        kept_for_all: bool = False,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """A person writes a note: kept from the start."""

        project = self._require_project(project_id)
        kind, subject = resolve_about(self.store, project, about)
        try:
            note = self._mutations(requested_by).add_note(
                project,
                text=text,
                about_kind=kind,
                about_id=subject,
                until=until,
                kept_for=kept_for,
                kept_for_all=kept_for_all,
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {"note": read_note(self.store, note, now=self._now())}

    def keep_note(
        self,
        project_id: str,
        ref: str,
        *,
        kept_for: Sequence[str] = (),
        kept_for_all: bool = False,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """A person keeps a note, optionally for named other projects or for all."""

        self._require_project(project_id)
        note = resolve_note(self.store, ref, project_id=project_id)
        try:
            kept = self._mutations(requested_by).keep_note(
                note, kept_for=kept_for, kept_for_all=kept_for_all
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {"note": read_note(self.store, kept, now=self._now())}

    def discard_note(
        self,
        project_id: str,
        ref: str,
        *,
        reason: str,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """A person discards a note, with a reason."""

        self._require_project(project_id)
        note = resolve_note(self.store, ref, project_id=project_id)
        try:
            discarded = self._mutations(requested_by).discard_note(note, reason)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {"note": read_note(self.store, discarded, now=self._now())}

    def fix_note(
        self,
        project_id: str,
        ref: str,
        *,
        severity: str = "S3",
        title: str | None = None,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """A person files a finding from a note and ties the note to it."""

        self._require_project(project_id)
        note = resolve_note(self.store, ref, project_id=project_id)
        try:
            fixed = self._mutations(requested_by).fix_note(
                note, severity=severity, title=title
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {
            "note": read_note(self.store, fixed.note, now=self._now()),
            "finding": read_finding(self.store, fixed.finding),
            "sighting": fixed.sighting,
        }
