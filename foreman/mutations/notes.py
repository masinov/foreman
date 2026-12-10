"""Writing notes for whoever works next (ADR-0053 decision 7).

A note is written in exactly two ways, both here: by an agent's signal
(:meth:`NoteMutations.write_note_by_signal`, from the step's run, under the
task's filing limit) and by a person (:meth:`NoteMutations.add_note`, kept
from the start). The engine writes none of its own. A later agent reports a
note wrong by a signal (:meth:`NoteMutations.report_note_wrong`), which hides
it until a person looks at it. A person's decisions on a note (keep it for
other projects, turn it into a fix, discard it) are a later task's.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import uuid4

from ..domain.findings import Finding
from ..domain.models import Project, Run, Task
from ..domain.notes import (
    ABOUT_PROJECT,
    AUTHOR_PERSON,
    AUTHOR_RUN,
    KEPT,
    REPORTED,
    REPORTED_WRONG,
    SHARED_ABOUT_KINDS,
    STANDING_STATES,
    STATE_WORDS,
    Note,
    NoteError,
    check_about,
    clean_note_text,
    clean_wrong_reason,
    parse_ends_at,
)
from . import authority
from .base import MutationBase, MutationError


class NoteMutations(MutationBase):
    """A person's note, an agent's note, and a note reported wrong."""

    def _note_text(self, text: str | None) -> str:
        try:
            return clean_note_text(text)
        except NoteError as exc:
            raise MutationError(f"Refused: {exc}") from exc

    def _ends_at(self, until: str | None) -> str | None:
        try:
            return parse_ends_at(until, self._now())
        except NoteError as exc:
            raise MutationError(f"Refused: {exc}") from exc

    def _about(self, kind: str, about_id: str | None) -> tuple[str, str | None]:
        try:
            return check_about(kind, about_id)
        except NoteError as exc:
            raise MutationError(f"Refused: {exc}") from exc

    # ── a person's note ──────────────────────────────────────────────────

    def add_note(
        self,
        project: Project,
        *,
        text: str,
        about_kind: str = ABOUT_PROJECT,
        about_id: str | None = None,
        until: str | None = None,
        kept_for: Iterable[str] = (),
    ) -> Note:
        """A person writes a note: it is kept from the start, by them.

        ``kept_for`` are other projects a note about a worker, a resource or
        a backend is kept for; the person must be of each. Only a person may
        write one this way: the engine, an agent and the manager may not.
        """

        if self.proposal_id is not None or not self.acting_as_person():  # type: ignore[attr-defined]
            who = self.actor or self.role
            raise MutationError(
                f"Only a person writes a note this way (ADR-0053 decision 7); {who} "
                f"({self.role}, via {self.via}) may not. An agent writes one by a signal."
            )
        clean = self._note_text(text)
        kind, subject = self._about(about_kind, about_id)
        ends_at = self._ends_at(until)
        others = list(dict.fromkeys(p.strip() for p in kept_for if p and p.strip()))
        others = [p for p in others if p != project.id]
        if others and kind not in SHARED_ABOUT_KINDS:
            raise MutationError(
                "Refused: only a note about a worker, a resource or a backend is kept for "
                "other projects; a note about the project stays in it."
            )
        for other in others:
            if self.store.get_project(other) is None:
                raise MutationError(f"Unknown project: {other}")
            self._require(other, authority.MEMBER, to="keep a note for this project")
        now = self._now().isoformat()
        person = self._who()
        with self._one_transaction():
            return self.store.save_note(
                Note(
                    id=f"note-{uuid4().hex[:12]}",
                    project_id=project.id,
                    note_key="",
                    text=clean,
                    about_kind=kind,
                    about_id=subject,
                    author_kind=AUTHOR_PERSON,
                    person=person,
                    state=KEPT,
                    ends_at=ends_at,
                    kept_by=person,
                    kept_at=now,
                    created_at=now,
                    updated_at=now,
                    kept_for=tuple(others),
                )
            )

    # ── an agent's note, by its signal ───────────────────────────────────

    def write_note_by_signal(
        self,
        project: Project,
        task: Task,
        *,
        run: Run,
        role_id: str,
        text: str,
        about_kind: str,
        about_id: str | None,
        signal_digest: str,
        limit: int,
        until: str | None = None,
        finding: Finding | None = None,
    ) -> tuple[Note, bool]:
        """Record the note an agent's ``note`` signal, or a finding's, carries: ``reported``.

        Returns ``(note, False)``, or ``(note, True)`` for a signal recorded
        before: it wrote that note, and this one writes nothing new (a
        resumed stream, a retried step). ``finding`` is the finding the note
        is tied to ("until this is fixed"). Refused with ``FilingRefused``
        when the task's agents have filed ``limit`` findings, tasks and notes
        by signal; with ``MutationError`` for a note that cannot be recorded.
        """

        clean = self._note_text(text)
        kind, subject = self._about(about_kind, about_id)
        ends_at = self._ends_at(until)
        if finding is not None and finding.project_id != project.id:
            raise MutationError("A note is tied to a finding of its own project.")
        with self._one_transaction():
            self.store.assert_task_fence(task.id)
            earlier = self.store.note_of_signal(project.id, signal_digest)
            if earlier is not None:
                return earlier, True
            if task.task_key:
                self._check_filing_limit(project, task.task_key, limit, "note")  # type: ignore[attr-defined]
            now = self._now().isoformat()
            note = self.store.save_note(
                Note(
                    id=f"note-{uuid4().hex[:12]}",
                    project_id=project.id,
                    note_key="",
                    text=clean,
                    about_kind=kind,
                    about_id=subject,
                    author_kind=AUTHOR_RUN,
                    run_id=run.id,
                    role_id=role_id,
                    task_key=task.task_key or None,
                    state=REPORTED,
                    finding_id=finding.id if finding is not None else None,
                    ends_at=ends_at,
                    signal_digest=signal_digest,
                    created_at=now,
                    updated_at=now,
                )
            )
            return note, False

    # ── a note reported wrong ────────────────────────────────────────────

    def report_note_wrong(
        self,
        project: Project,
        task: Task,
        *,
        run: Run,
        role_id: str,
        note_ref: str,
        reason: str,
    ) -> tuple[Note, bool]:
        """An agent reports a note wrong: it is hidden, and waits for a person.

        The note is one of the project's, or one a person kept for it, by
        key. Returns ``(note, False)``, or ``(note, True)`` when this run had
        reported it wrong already. A note that does not stand (discarded,
        ended, reported wrong by another) is refused.
        """

        why = self._wrong_reason(reason)
        with self._one_transaction():
            self.store.assert_task_fence(task.id)
            note = self._note_for(project, note_ref)
            if note.state == REPORTED_WRONG and note.wrong_run_id == run.id:
                return note, True
            if note.state not in STANDING_STATES:
                raise MutationError(
                    f"Refused: note {note.note_key} is {STATE_WORDS[note.state]}; only a note "
                    "that stands is reported wrong."
                )
            now = self._now().isoformat()
            note.state = REPORTED_WRONG
            note.wrong_reason = why
            note.wrong_run_id = run.id
            note.wrong_role_id = role_id
            note.wrong_at = now
            note.updated_at = now
            return self.store.save_note(note), False

    def _wrong_reason(self, reason: str | None) -> str:
        try:
            return clean_wrong_reason(reason)
        except NoteError as exc:
            raise MutationError(f"Refused: {exc}") from exc

    def _note_for(self, project: Project, ref: str) -> Note:
        """A note of the project by key or id, or one kept for it. Inside the transaction."""

        clean = (ref or "").strip()
        note = self.store.get_note(clean)
        if note is None:
            own = self.store.find_notes_by_key(clean, project_id=project.id)
            if own:
                note = own[0]
            else:
                kept = [n for n in self.store.find_notes_by_key(clean) if project.id in n.kept_for]
                note = kept[0] if len(kept) == 1 else None
        if note is None or not (note.project_id == project.id or project.id in note.kept_for):
            raise MutationError(f"Unknown note in {project.id}: {clean}")
        return note
