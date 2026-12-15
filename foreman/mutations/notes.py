"""Writing and deciding notes for whoever works next (ADR-0053 decision 7).

A note is written in two ways, both here: by an agent's signal
(:meth:`NoteMutations.write_note_by_signal`, from the step's run, under the
task's filing limit) and by a person (:meth:`NoteMutations.add_note`, kept
from the start, including when keeping an answer to a question). The engine
writes none of its own.

A later agent reports a note wrong by a signal
(:meth:`NoteMutations.report_note_wrong`), which hides it until a person looks
at it. A person decides notes: keep (:meth:`NoteMutations.keep_note`, for
named projects or for all when the note is about a shared machine, resource
or backend), discard (:meth:`NoteMutations.discard_note`), or turn into a
finding (:meth:`NoteMutations.fix_note`). Every decision records who made it
and when in ``note_decisions``. Notes tied to a finding end when the finding
is closed (:meth:`NoteMutations.end_notes_for_closed_task` and the hooks in
``FindingMutations`` and ``TaskMutations``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from ..domain.findings import (
    BEING_FIXED,
    OPEN,
    OPEN_AGAIN,
    STATE_WORDS as FINDING_STATE_WORDS,
    Finding,
    cut_to_limit,
    one_line,
)
from ..domain.models import Project, Run, Task
from ..domain.notes import (
    ABOUT_PROJECT,
    ABOUT_RESOURCE,
    ABOUT_WORKER,
    AUTHOR_PERSON,
    AUTHOR_RUN,
    DECISION_DISCARDED,
    DECISION_ENDED,
    DECISION_FIXED,
    DECISION_KEPT,
    DECISION_REPORTED_WRONG,
    DISCARDED,
    ENDED,
    KEPT,
    REPORTED,
    REPORTED_WRONG,
    SHARED_ABOUT_KINDS,
    STANDING_STATES,
    STATE_WORDS,
    Note,
    NoteDecision,
    NoteError,
    check_about,
    clean_discard_reason,
    clean_note_text,
    clean_wrong_reason,
    note_state,
    parse_ends_at,
)
from . import authority
from .base import MutationBase, MutationError

_FINDING_STILL_OPEN = frozenset({OPEN, OPEN_AGAIN, BEING_FIXED})


@dataclass(frozen=True)
class NoteFixed:
    """A note turned into a finding (ADR-0045) and tied to it."""

    note: Note
    finding: Finding
    sighting: bool = False


class NoteMutations(MutationBase):
    """A person's note, an agent's note, a note reported wrong, and a person's decisions."""

    def _require_person_for_note(self, verb: str) -> None:
        if self.proposal_id is not None:
            raise MutationError(
                f"A manager's proposal cannot {verb} a note: only a person decides notes "
                "(ADR-0053 decision 7)."
            )
        if not self.acting_as_person():  # type: ignore[attr-defined]
            who = self.actor or self.role
            raise MutationError(
                f"Only a person may {verb} a note (ADR-0053 decision 7); {who} "
                f"({self.role}, via {self.via}) may not."
            )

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

    def _validate_kept_for(
        self,
        project_id: str,
        kind: str,
        kept_for: Iterable[str],
        kept_for_all: bool,
    ) -> tuple[list[str], bool]:
        """Validate ``kept_for`` / ``kept_for_all`` and check authority for each target project.

        Named other projects require membership in each; keeping for all
        projects requires an administrator (ADR-0050 section 2).
        """

        raw = list(dict.fromkeys(p.strip() for p in kept_for if p and p.strip()))
        for_all = bool(kept_for_all)
        named: list[str] = []
        for item in raw:
            if item.lower() == "all" and self.store.get_project(item) is None:
                for_all = True
            else:
                named.append(item)
        others = [p for p in named if p != project_id]
        if for_all and others:
            raise MutationError(
                "Refused: name specific projects with --for, or keep for all projects, not both."
            )
        if (others or for_all) and kind not in SHARED_ABOUT_KINDS:
            raise MutationError(
                "Refused: only a note about a worker, a resource or a backend is kept for "
                "other projects; a note about the project stays in it."
            )
        if for_all:
            authority.require(
                self.store,
                self.person,
                None,
                authority.ADMINISTRATOR,
                to="keep a note for every project",
            )
            return [], True
        for other in others:
            if self.store.get_project(other) is None:
                raise MutationError(f"Unknown project: {other}")
            self._require(other, authority.MEMBER, to="keep a note for this project")
        return others, False

    def _record_note_decision(
        self,
        note: Note,
        *,
        kind: str,
        actor: str,
        at: str,
        via: str | None = None,
        reason: str | None = None,
        detail: Mapping[str, object] | None = None,
    ) -> NoteDecision:
        return self.store.save_note_decision(
            NoteDecision(
                id=f"ndec-{uuid4().hex[:12]}",
                note_id=note.id,
                project_id=note.project_id,
                kind=kind,
                actor=actor,
                via=via,
                reason=reason,
                detail={k: v for k, v in (detail or {}).items() if v is not None},
                at=at,
            )
        )

    def _refresh_note(self, note: Note) -> Note:
        fresh = self.store.get_note(note.id)
        if fresh is None:
            raise MutationError(f"Note not found: {note.note_key or note.id}")
        for name in Note.__slots__:
            setattr(note, name, getattr(fresh, name))
        return note

    def _current_note_state(self, note: Note, now: datetime) -> str:
        finding_open: bool | None = None
        if note.finding_id:
            finding = self.store.get_finding(note.finding_id)
            if finding is not None:
                finding_state = self.store.finding_states([finding]).get(finding.id)
                finding_open = finding_state in _FINDING_STILL_OPEN
        return note_state(note, now=now, finding_open=finding_open)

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
        kept_for_all: bool = False,
        task_key: str | None = None,
        from_answer: bool = False,
    ) -> Note:
        """A person writes a note: it is kept from the start, by them.

        ``kept_for`` are other projects a note about a worker, a resource or
        a backend is kept for; the person must be of each (or an administrator
        for ``kept_for_all``). Only a person may write one this way: the
        engine, an agent and the manager may not.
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
        others, for_all = self._validate_kept_for(project.id, kind, kept_for, kept_for_all)
        now = self._now().isoformat()
        person = self._who()
        with self._one_transaction():
            note = self.store.save_note(
                Note(
                    id=f"note-{uuid4().hex[:12]}",
                    project_id=project.id,
                    note_key="",
                    text=clean,
                    about_kind=kind,
                    about_id=subject,
                    author_kind=AUTHOR_PERSON,
                    task_key=task_key or None,
                    person=person,
                    state=KEPT,
                    ends_at=ends_at,
                    kept_by=person,
                    kept_at=now,
                    created_at=now,
                    updated_at=now,
                    kept_for=tuple(others),
                    kept_for_all=for_all,
                )
            )
            detail: dict[str, object] = {"written_kept": True}
            if others:
                detail["kept_for"] = others
            if for_all:
                detail["kept_for_all"] = True
            if from_answer:
                detail["from_answer"] = True
                if task_key:
                    detail["task_key"] = task_key
            self._record_note_decision(
                note,
                kind=DECISION_KEPT,
                actor=person,
                via=self.via,
                at=now,
                detail=detail,
            )
            return note

    # ── a person's decisions ─────────────────────────────────────────────

    def keep_note(
        self,
        note: Note,
        *,
        kept_for: Iterable[str] = (),
        kept_for_all: bool = False,
    ) -> Note:
        """A person keeps a note (reported, reported wrong, or already kept).

        For a note about a worker, a resource or a backend, ``kept_for`` names
        other projects it is kept for (the person must be of each) and
        ``kept_for_all`` keeps it for every project (requires an
        administrator).
        """

        self._require_person_for_note("keep")
        now_dt = self._now()
        now = now_dt.isoformat()
        person = self._who()
        with self._one_transaction():
            self._refresh_note(note)
            state = self._current_note_state(note, now_dt)
            if state == DISCARDED:
                raise MutationError(f"Refused: note {note.note_key} is discarded; it cannot be kept.")
            if state == ENDED:
                raise MutationError(f"Refused: note {note.note_key} has ended; it cannot be kept.")
            others, for_all = self._validate_kept_for(
                note.project_id, note.about_kind, kept_for, kept_for_all
            )
            merged_for = tuple(dict.fromkeys([*note.kept_for, *others]))
            note.state = KEPT
            note.kept_by = person
            note.kept_at = now
            note.kept_for = merged_for
            note.kept_for_all = note.kept_for_all or for_all
            # Keeping a note reported wrong clears the active wrong state; the
            # earlier wrong report stays in note_decisions.
            if note.wrong_at is not None:
                note.wrong_reason = None
                note.wrong_run_id = None
                note.wrong_role_id = None
                note.wrong_at = None
            note.updated_at = now
            self.store.save_note(note)
            detail: dict[str, object] = {"previous_state": state}
            if others:
                detail["kept_for"] = others
            if for_all:
                detail["kept_for_all"] = True
            self._record_note_decision(
                note,
                kind=DECISION_KEPT,
                actor=person,
                via=self.via,
                at=now,
                detail=detail,
            )
            return note

    def discard_note(self, note: Note, reason: str) -> Note:
        """A person discards a note, with the reason."""

        self._require_person_for_note("discard")
        try:
            why = clean_discard_reason(reason)
        except NoteError as exc:
            raise MutationError(f"Refused: {exc}") from exc
        now_dt = self._now()
        now = now_dt.isoformat()
        person = self._who()
        with self._one_transaction():
            self._refresh_note(note)
            state = self._current_note_state(note, now_dt)
            if state == DISCARDED:
                raise MutationError(f"Refused: note {note.note_key} is already discarded.")
            if state == ENDED:
                raise MutationError(f"Refused: note {note.note_key} has ended.")
            note.state = DISCARDED
            note.discard_reason = why
            note.discarded_by = person
            note.discarded_at = now
            note.updated_at = now
            self.store.save_note(note)
            self._record_note_decision(
                note,
                kind=DECISION_DISCARDED,
                actor=person,
                via=self.via,
                reason=why,
                at=now,
                detail={"previous_state": state},
            )
            return note

    def fix_note(
        self,
        note: Note,
        *,
        severity: str = "S3",
        title: str | None = None,
    ) -> NoteFixed:
        """A person turns a note into a finding (ADR-0045) and ties the note to it.

        The note is kept until the finding is closed; when the finding closes,
        the note ends.
        """

        self._require_person_for_note("turn into a fix")
        now_dt = self._now()
        now = now_dt.isoformat()
        person = self._who()
        with self._one_transaction():
            self._refresh_note(note)
            state = self._current_note_state(note, now_dt)
            if state == REPORTED_WRONG:
                raise MutationError(
                    f"Refused: note {note.note_key} was reported wrong; keep it again or discard it."
                )
            if state == DISCARDED:
                raise MutationError(f"Refused: note {note.note_key} is discarded.")
            if state == ENDED:
                raise MutationError(f"Refused: note {note.note_key} has ended.")
            if note.finding_id:
                existing = self.store.get_finding(note.finding_id)
                named = existing.finding_key if existing is not None else note.finding_id
                raise MutationError(
                    f"Refused: note {note.note_key} is already tied to finding {named}."
                )
            project = self.store.get_project(note.project_id)
            if project is None:
                raise MutationError(f"Project not found: {note.project_id}")
            about_label = self._about_label(note)
            author_label = self._author_display(note)
            finding_title = (title or "").strip() or (
                cut_to_limit("title", one_line(note.text)) or "Note turned into a finding"
            )
            finding_detail = (
                f"From note {note.note_key} (about {about_label}, written by {author_label}):\n\n"
                f"{note.text}"
            )
            finding_evidence = (
                f"Filed from note {note.note_key} ({author_label}, {note.created_at})."
            )
            found_task = (
                self.store.task_by_key(project.id, note.task_key) if note.task_key else None
            )
            found_run_id: str | None = None
            if note.run_id:
                run = self.store.get_run(note.run_id)
                if (
                    run is not None
                    and run.project_id == project.id
                    and (found_task is None or run.task_id == found_task.id)
                ):
                    found_run_id = run.id
            reported = self.report_finding(  # type: ignore[attr-defined]
                project,
                title=finding_title,
                severity=severity,
                detail=finding_detail,
                evidence=finding_evidence,
                found_task=found_task,
                found_run_id=found_run_id,
            )
            finding = reported.finding
            f_state = self.store.finding_states([finding]).get(finding.id)
            if f_state not in _FINDING_STILL_OPEN:
                raise MutationError(
                    f"Refused: this repeats {finding.finding_key}, which is "
                    f"{FINDING_STATE_WORDS.get(f_state or '', f_state)}; discard the note "
                    f"or undo {finding.finding_key} first."
                )
            note.finding_id = finding.id
            note.state = KEPT
            note.kept_by = person
            note.kept_at = now
            note.updated_at = now
            self.store.save_note(note)
            self._record_note_decision(
                note,
                kind=DECISION_FIXED,
                actor=person,
                via=self.via,
                at=now,
                detail={
                    "previous_state": state,
                    "finding_id": finding.id,
                    "finding_key": finding.finding_key,
                    "sighting": reported.sighting,
                },
            )
            return NoteFixed(note=note, finding=finding, sighting=reported.sighting)

    def _author_display(self, note: Note) -> str:
        if note.author_kind == AUTHOR_PERSON and note.person and note.person.startswith("person:"):
            person = self.store.get_person(note.person.removeprefix("person:"))
            if person is not None:
                return person.login
        return note.written_by

    def _about_label(self, note: Note) -> str:
        if note.about_kind == ABOUT_PROJECT:
            return "the project"
        if note.about_kind == ABOUT_WORKER and note.about_id:
            worker = self.store.get_worker(note.about_id)
            return f"worker {worker.name if worker is not None else note.about_id}"
        if note.about_kind == ABOUT_RESOURCE and note.about_id:
            resource = self.store.get_resource(note.about_id)
            return f"resource {resource.name if resource is not None else note.about_id}"
        return f"{note.about_kind} {note.about_id}"

    # ── ending notes when findings close ─────────────────────────────────

    def _end_notes_for_closed_findings(
        self,
        findings: Sequence[Finding],
        *,
        closed_states: Mapping[str, str] | None = None,
    ) -> list[Note]:
        """End every non-terminal note tied to a closed finding (or its duplicates).

        Called inside the transaction that closes the finding(s).
        """

        if not findings:
            return []
        expanded: dict[str, Finding] = {f.id: f for f in findings}
        for finding in list(findings):
            for dup in self.store.duplicates_of(finding.id):
                expanded.setdefault(dup.id, dup)
        all_findings = list(expanded.values())
        states = (
            dict(closed_states)
            if closed_states is not None
            else self.store.finding_states(all_findings)
        )
        # Ensure any duplicate expanded above has its state known too.
        missing = [f for f in all_findings if f.id not in states]
        if missing:
            states.update(self.store.finding_states(missing))
        closed = {
            fid: st
            for fid, st in states.items()
            if st not in _FINDING_STILL_OPEN
        }
        if not closed:
            return []
        notes = self.store.notes_for_findings(closed.keys())
        if not notes:
            return []
        now = self._now().isoformat()
        actor = self._who()
        ended: list[Note] = []
        for note in notes:
            if not note.finding_id or note.finding_id not in closed:
                continue
            finding = expanded[note.finding_id]
            f_state = closed[note.finding_id]
            reason = f"finding {finding.finding_key} {FINDING_STATE_WORDS.get(f_state, f_state)}"
            previous = note.state
            note.state = ENDED
            note.ended_at = now
            note.ended_reason = reason
            note.updated_at = now
            self.store.save_note(note)
            self._record_note_decision(
                note,
                kind=DECISION_ENDED,
                actor=actor,
                via=self.via,
                reason=reason,
                at=now,
                detail={
                    "previous_state": previous,
                    "finding_id": finding.id,
                    "finding_key": finding.finding_key,
                    "finding_state": f_state,
                },
            )
            ended.append(note)
        return ended

    def _end_notes_for_closed_task(self, task: Task) -> list[Note]:
        """End notes tied to findings accepted into ``task``, now that ``task`` is done."""

        if not task.task_key:
            return []
        accepted = self.store.findings_of_tasks([(task.project_id, task.task_key)]).get(
            (task.project_id, task.task_key), []
        )
        if not accepted:
            return []
        return self._end_notes_for_closed_findings(accepted)

    def end_notes_for_closed_task(self, project: Project, task: Task) -> list[Note]:
        """End notes tied to findings closed by ``task`` reaching ``done`` (used by the workflow runner)."""

        with self._one_transaction():
            return self._end_notes_for_closed_task(task)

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

        The note is one of the project's, or one a person kept for it (or for
        all), by key. Returns ``(note, False)``, or ``(note, True)`` when this
        run had reported it wrong already. A note that does not stand
        (discarded, ended, reported wrong by another) is refused.
        """

        why = self._wrong_reason(reason)
        now_dt = self._now()
        now = now_dt.isoformat()
        with self._one_transaction():
            self.store.assert_task_fence(task.id)
            note = self._note_for(project, note_ref)
            if note.state == REPORTED_WRONG and note.wrong_run_id == run.id:
                return note, True
            current = self._current_note_state(note, now_dt)
            if current not in STANDING_STATES:
                raise MutationError(
                    f"Refused: note {note.note_key} is {STATE_WORDS[current]}; only a note "
                    "that stands is reported wrong."
                )
            note.state = REPORTED_WRONG
            note.wrong_reason = why
            note.wrong_run_id = run.id
            note.wrong_role_id = role_id
            note.wrong_at = now
            note.updated_at = now
            saved = self.store.save_note(note)
            self._record_note_decision(
                saved,
                kind=DECISION_REPORTED_WRONG,
                actor=f"agent:{role_id}",
                via="signal",
                reason=why,
                at=now,
                detail={
                    "previous_state": current,
                    "run_id": run.id,
                    "role_id": role_id,
                    "task_key": task.task_key or None,
                },
            )
            return saved, False

    def _wrong_reason(self, reason: str | None) -> str:
        try:
            return clean_wrong_reason(reason)
        except NoteError as exc:
            raise MutationError(f"Refused: {exc}") from exc

    def _note_for(self, project: Project, ref: str) -> Note:
        """A note of the project by key or id, or one kept for it (or all). Inside the transaction."""

        clean = (ref or "").strip()
        note = self.store.get_note(clean)
        if note is None:
            own = self.store.find_notes_by_key(clean, project_id=project.id)
            if own:
                note = own[0]
            else:
                kept = [
                    n
                    for n in self.store.find_notes_by_key(clean)
                    if n.kept_for_all or project.id in n.kept_for
                ]
                note = kept[0] if len(kept) == 1 else None
        if note is None or not (
            note.project_id == project.id or note.kept_for_all or project.id in note.kept_for
        ):
            raise MutationError(f"Unknown note in {project.id}: {clean}")
        return note
