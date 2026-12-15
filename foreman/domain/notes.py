"""Notes for whoever works next (ADR-0053 decision 7): the record and its rules.

A note is a short text, written as "when ..., do ...", for whoever works
next. It is **about** one of: the project, a machine (a worker), a resource
or a backend. It is **written** by a run of an agent (by a signal) or by a
person; the engine writes none. Its **state** is ``reported`` (an agent
wrote it, nobody has decided), ``kept`` (a person keeps it, or wrote it),
``discarded``, ``reported_wrong`` (a later agent said it is wrong, which
hides it until a person looks) or ``ended``. Its **reason** to stand is an
open finding it is tied to, a date it ends, or a person keeping it.

A note that stands (``reported`` or ``kept``) has ended once its date has
passed or once the finding it is tied to is no longer open: that is worked
out here when it is read (:func:`note_state`), never written by the engine.

Nothing here reads the database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from .findings import has_visible, parse_time

#: The longest a note's text may be, in characters: a note is short.
NOTE_TEXT_LIMIT = 500
#: The longest the reason a note is reported wrong may be, in characters.
NOTE_WRONG_REASON_LIMIT = 2_000
#: The longest the reason a note is discarded may be, in characters.
NOTE_DISCARD_REASON_LIMIT = 2_000

#: What a note may be about.
ABOUT_PROJECT = "project"
ABOUT_WORKER = "worker"
ABOUT_RESOURCE = "resource"
ABOUT_BACKEND = "backend"
ABOUT_KINDS: tuple[str, ...] = (ABOUT_PROJECT, ABOUT_WORKER, ABOUT_RESOURCE, ABOUT_BACKEND)
#: The subjects a note may be kept for other projects about: what projects share.
SHARED_ABOUT_KINDS: frozenset[str] = frozenset({ABOUT_WORKER, ABOUT_RESOURCE, ABOUT_BACKEND})

#: Who wrote a note.
AUTHOR_RUN = "run"
AUTHOR_PERSON = "person"
AUTHOR_KINDS: tuple[str, ...] = (AUTHOR_RUN, AUTHOR_PERSON)

#: A note's states, as stored.
REPORTED = "reported"
KEPT = "kept"
DISCARDED = "discarded"
REPORTED_WRONG = "reported_wrong"
ENDED = "ended"
NOTE_STATES: tuple[str, ...] = (REPORTED, KEPT, DISCARDED, REPORTED_WRONG, ENDED)
#: The states in which a note stands, and may be shown to a step.
STANDING_STATES: frozenset[str] = frozenset({REPORTED, KEPT})

STATE_WORDS: dict[str, str] = {
    REPORTED: "reported",
    KEPT: "kept",
    DISCARDED: "discarded",
    REPORTED_WRONG: "reported wrong",
    ENDED: "ended",
}

#: A note's reasons to stand.
REASON_FINDING = "finding"
REASON_DATE = "date"
REASON_KEPT = "kept"
NOTE_REASONS: tuple[str, ...] = (REASON_FINDING, REASON_DATE, REASON_KEPT)

#: ``note_acceptance``: which notes a step may be shown. ``reported``: a
#: reported note at once (the default); ``kept``: only the notes a person kept.
ACCEPT_REPORTED = "reported"
ACCEPT_KEPT = "kept"
NOTE_ACCEPTANCE_VALUES: tuple[str, ...] = (ACCEPT_REPORTED, ACCEPT_KEPT)

#: A note's decision history kinds.
DECISION_KEPT = "kept"
DECISION_DISCARDED = "discarded"
DECISION_FIXED = "fixed"
DECISION_REPORTED_WRONG = "reported_wrong"
DECISION_ENDED = "ended"
NOTE_DECISION_KINDS: tuple[str, ...] = (
    DECISION_KEPT,
    DECISION_DISCARDED,
    DECISION_FIXED,
    DECISION_REPORTED_WRONG,
    DECISION_ENDED,
)
DECISION_WORDS: dict[str, str] = {
    DECISION_KEPT: "kept",
    DECISION_DISCARDED: "discarded",
    DECISION_FIXED: "filed finding",
    DECISION_REPORTED_WRONG: "reported wrong",
    DECISION_ENDED: "ended",
}

#: ``FOR-N12``: a project's key prefix, ``-N`` and a number.
NOTE_KEY_PATTERN = re.compile(r"^[A-Za-z0-9]+-N\d+$")


class NoteError(ValueError):
    """A note, or what it is about, is not one that can be recorded. The message says why."""


@dataclass(slots=True)
class Note:
    """One note: what it says, what it is about, who wrote it, its state and reasons.

    ``about_id`` names the worker, the resource (by id) or the backend; it is
    ``None`` for a note about the project. ``run_id``, ``role_id`` and
    ``task_key`` say which run of which role (of which task) wrote it;
    ``person`` who did, for a person's. ``finding_id`` is the finding it is
    tied to, ``ends_at`` the time it ends, ``kept_by``/``kept_at`` the person
    who keeps it. ``kept_for`` are the other projects a person kept a note
    about a shared subject for.
    """

    id: str
    project_id: str
    note_key: str
    text: str
    about_kind: str
    author_kind: str
    state: str
    created_at: str
    about_id: str | None = None
    run_id: str | None = None
    role_id: str | None = None
    task_key: str | None = None
    person: str | None = None
    finding_id: str | None = None
    ends_at: str | None = None
    kept_by: str | None = None
    kept_at: str | None = None
    wrong_reason: str | None = None
    wrong_run_id: str | None = None
    wrong_role_id: str | None = None
    wrong_at: str | None = None
    signal_digest: str | None = None
    updated_at: str | None = None
    kept_for: tuple[str, ...] = field(default_factory=tuple)
    kept_for_all: bool = False
    discard_reason: str | None = None
    discarded_by: str | None = None
    discarded_at: str | None = None
    ended_at: str | None = None
    ended_reason: str | None = None

    @property
    def reasons(self) -> tuple[str, ...]:
        """Why it stands: the finding it is tied to, its date, a person keeping it."""

        found = []
        if self.finding_id:
            found.append(REASON_FINDING)
        if self.ends_at:
            found.append(REASON_DATE)
        if self.kept_by:
            found.append(REASON_KEPT)
        return tuple(found)

    @property
    def written_by(self) -> str:
        """Who wrote it, in words: ``agent:<role> (run <id>)`` or the person."""

        if self.author_kind == AUTHOR_RUN:
            return f"agent:{self.role_id} (run {self.run_id})"
        return self.person or "a person"


@dataclass(frozen=True, slots=True)
class NoteDecision:
    """One decision or lifecycle event in a note's history: who made it, what, why, when."""

    id: str
    note_id: str
    project_id: str
    kind: str
    actor: str
    at: str
    via: str | None = None
    reason: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    seq: int | None = None


def clean_note_text(text: str | None) -> str:
    """A note's text as stored: stripped, with something visible, within its limit."""

    clean = (text or "").strip()
    if not has_visible(clean):
        raise NoteError("A note needs a text with something visible in it.")
    if len(clean) > NOTE_TEXT_LIMIT:
        raise NoteError(
            f"A note is short: its text is {len(clean)} characters long; the limit is "
            f"{NOTE_TEXT_LIMIT}."
        )
    return clean


def clean_wrong_reason(reason: str | None) -> str:
    """Why a note is wrong, as stored: required, within its limit."""

    clean = (reason or "").strip()
    if not has_visible(clean):
        raise NoteError("A note reported wrong needs a reason with something visible in it.")
    if len(clean) > NOTE_WRONG_REASON_LIMIT:
        raise NoteError(
            f"The reason is {len(clean)} characters long; the limit is {NOTE_WRONG_REASON_LIMIT}."
        )
    return clean


def clean_discard_reason(reason: str | None) -> str:
    """Why a note is discarded, as stored: required, within its limit."""

    clean = (reason or "").strip()
    if not has_visible(clean):
        raise NoteError("Say why the note is discarded.")
    if len(clean) > NOTE_DISCARD_REASON_LIMIT:
        raise NoteError(
            f"The reason is {len(clean)} characters long; the limit is {NOTE_DISCARD_REASON_LIMIT}."
        )
    return clean


def check_about(kind: str, about_id: str | None) -> tuple[str, str | None]:
    """``(kind, id)`` checked against the closed list: a project's note names nothing else."""

    if kind not in ABOUT_KINDS:
        raise NoteError(
            f"A note is about one of: {', '.join(ABOUT_KINDS)}; {kind!r} is not one."
        )
    clean = (about_id or "").strip() or None
    if kind == ABOUT_PROJECT and clean is not None:
        raise NoteError("A note about the project names nothing else.")
    if kind != ABOUT_PROJECT and clean is None:
        raise NoteError(f"A note about a {kind} names which one.")
    return kind, clean


def split_about(text: str | None) -> tuple[str, str | None]:
    """``project``, ``worker:<name>``, ``resource:<name>``, ``backend:<name>`` as ``(kind, name)``.

    The name is not resolved here; a bare ``worker``, ``resource`` or
    ``backend`` has no name (``None``), for whoever reads it to fill in.
    """

    clean = (text or "").strip()
    if not clean:
        raise NoteError(f"Say what the note is about: one of {', '.join(ABOUT_KINDS)}.")
    kind, _, name = clean.partition(":")
    kind = kind.strip().lower()
    if kind == "machine":
        kind = ABOUT_WORKER
    if kind not in ABOUT_KINDS:
        raise NoteError(
            f"A note is about one of: {', '.join(ABOUT_KINDS)}; {kind!r} is not one."
        )
    return kind, (name.strip() or None)


def parse_ends_at(text: str | None, now: datetime) -> str | None:
    """The time a note ends, from a date (``2026-12-31``, the end of that day, UTC) or a time.

    ``None`` for no date. A time that is not after ``now`` is refused: a note
    would end before it was read.
    """

    clean = (text or "").strip()
    if not clean:
        return None
    moment: datetime | None
    try:
        day = date.fromisoformat(clean)
    except ValueError:
        moment = parse_time(clean)
        if moment is None:
            raise NoteError(
                f"{clean!r} is not a date (2026-12-31) or a time (2026-12-31T18:00:00Z)."
            ) from None
    else:
        moment = datetime.combine(day + timedelta(days=1), time(), tzinfo=timezone.utc)
    if moment <= now:
        raise NoteError(f"A note's end ({clean}) must be after now.")
    return moment.astimezone(timezone.utc).isoformat()


def note_state(note: Note, *, now: datetime, finding_open: bool | None = None) -> str:
    """A note's state as it is now: a note whose reason has passed has ended.

    ``finding_open`` is whether the finding the note is tied to is still
    open (its state is open, open again or being fixed); ``None`` when the
    note is tied to none.
    """

    if note.state in (DISCARDED, ENDED):
        return note.state
    ends = parse_time(note.ends_at)
    if ends is not None and ends <= now:
        return ENDED
    if note.finding_id and finding_open is False:
        return ENDED
    return note.state


def is_note_key(text: str) -> bool:
    return bool(NOTE_KEY_PATTERN.match((text or "").strip()))
