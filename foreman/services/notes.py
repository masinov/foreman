"""Reading notes, and a person writing one, for the API and the CLI alike (ADR-0053 decision 7).

Notes are written by ``foreman.mutations.notes``; this module reads a
project's own and works out each one's state as it is now (a note whose
date passed or whose finding is no longer open has ended), so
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
    NOTE_STATES,
    REPORTED,
    REPORTED_WRONG,
    STATE_WORDS,
    Note,
    NoteError,
    is_note_key,
    note_state,
    split_about,
)
from ..mutations import MutationError
from ..store import ForemanStore
from .base import Service
from .errors import InvalidRequestError, NotFoundError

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


def _about_name(store: ForemanStore, note: Note) -> str | None:
    if note.about_kind == ABOUT_WORKER and note.about_id:
        worker = store.get_worker(note.about_id)
        return worker.name if worker is not None else None
    if note.about_kind == ABOUT_RESOURCE and note.about_id:
        resource = store.get_resource(note.about_id)
        return resource.name if resource is not None else None
    return note.about_id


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


def serialize_note(
    store: ForemanStore,
    note: Note,
    state: str,
    *,
    given_to: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One note as every surface shows it."""

    finding = store.get_finding(note.finding_id) if note.finding_id else None
    return {
        "id": note.id,
        "project_id": note.project_id,
        "note_key": note.note_key,
        "text": note.text,
        "about": {"kind": note.about_kind, "id": note.about_id, "name": _about_name(store, note)},
        "written_by": {
            "kind": note.author_kind,
            "run_id": note.run_id,
            "role_id": note.role_id,
            "task_key": note.task_key,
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


def read_notes(
    store: ForemanStore,
    project: Project,
    *,
    states: Iterable[str] = (),
    about: Iterable[str] = (),
    now: datetime | None = None,
) -> dict[str, Any]:
    """A project's own notes: those waiting for a person first (reported wrong, then reported), then the rest, newest first."""

    wanted_states = [s for s in states if s]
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
    state = _states_now(store, [note], now or datetime.now(timezone.utc))[note.id]
    given = store.note_given_summary([note.id])
    return serialize_note(store, note, state, given_to=given.get(note.id))


class NoteService(Service):
    """Notes for the API: a project's list, one note, and a person writing one."""

    def list_notes(
        self,
        project_id: str,
        *,
        states: Sequence[str] = (),
        about: Sequence[str] = (),
    ) -> dict[str, Any]:
        project = self._require_project(project_id)
        return read_notes(self.store, project, states=states, about=about, now=self._now())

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
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """A person writes a note: kept from the start."""

        project = self._require_project(project_id)
        kind, subject = resolve_about(self.store, project, about)
        try:
            note = self._mutations(requested_by).add_note(
                project, text=text, about_kind=kind, about_id=subject, until=until, kept_for=kept_for
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {"note": read_note(self.store, note, now=self._now())}
