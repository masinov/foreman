"""Which notes a step may be shown (ADR-0053 decision 7): one function, and nothing else.

:func:`notes_for_step` is the only reader of notes for a step. It holds the
rules that contain a note an agent reported, which are part of the decision
and not an option:

- a note is shown only within its project, until a person keeps it for
  others (a note about a worker, a resource or a backend);
- where the project's ``note_acceptance`` is ``kept``, only the notes a
  person kept are shown;
- a note discarded, reported wrong or ended is never shown: one whose date
  has passed, or whose finding is no longer open, has ended.

Delivering the notes to a step's prompt, and recording which step was given
which, is a later task's; it calls this function.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone

from ..domain.findings import BEING_FIXED, OPEN, OPEN_AGAIN
from ..domain.models import Project
from ..domain.notes import (
    ABOUT_BACKEND,
    ABOUT_RESOURCE,
    ABOUT_WORKER,
    ACCEPT_KEPT,
    KEPT,
    STANDING_STATES,
    Note,
    note_state,
)
from ..store import ForemanStore
from .limits import resolve_project_settings

#: The states of a finding in which a note tied to it stands.
_FINDING_STILL_OPEN: frozenset[str] = frozenset({OPEN, OPEN_AGAIN, BEING_FIXED})


def notes_for_step(
    store: ForemanStore,
    project: Project,
    *,
    backend: str | None = None,
    worker_id: str | None = None,
    resource_ids: Iterable[str] = (),
    now: datetime | None = None,
    limit: int | None = None,
) -> list[Note]:
    """The notes a step of ``project`` may be shown: kept ones first, then the newest.

    The step is described by what it concerns: its project, its backend,
    the worker that runs it (once one has claimed it) and the resources it
    holds. ``limit`` keeps the first that many. Where the project has notes
    off, none.
    """

    settings = resolve_project_settings(project)
    if not settings.notes:
        return []
    moment = now or datetime.now(timezone.utc)
    subjects: list[tuple[str, str]] = []
    if backend:
        subjects.append((ABOUT_BACKEND, backend))
    if worker_id:
        subjects.append((ABOUT_WORKER, worker_id))
    subjects.extend((ABOUT_RESOURCE, resource_id) for resource_id in resource_ids if resource_id)
    candidates = store.note_candidates(project.id, subjects=subjects, states=STANDING_STATES)
    tied = [note.finding_id for note in candidates if note.finding_id]
    findings = store.findings_by_ids(tied) if tied else {}
    finding_states = store.finding_states(list(findings.values())) if findings else {}

    shown: list[Note] = []
    for note in candidates:
        # Only within its project, until a person keeps it for another (or for all).
        if note.project_id != project.id and not (
            note.state == KEPT and (note.kept_for_all or project.id in note.kept_for)
        ):
            continue
        # Only kept notes, where the project says so.
        if settings.note_acceptance == ACCEPT_KEPT and note.state != KEPT:
            continue
        # Never one that is discarded, reported wrong or ended.
        finding_open = (
            finding_states.get(note.finding_id) in _FINDING_STILL_OPEN if note.finding_id else None
        )
        if note_state(note, now=moment, finding_open=finding_open) not in STANDING_STATES:
            continue
        shown.append(note)
    # Kept first, then the newest (the candidates come newest first).
    shown.sort(key=lambda note: note.state != KEPT)
    return shown[:limit] if limit is not None else shown
