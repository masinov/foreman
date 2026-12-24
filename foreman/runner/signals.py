"""Signal parsing helpers for Foreman runners."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from ..domain.findings import FIELD_LIMITS, SEVERITIES, has_visible, parse_time, too_long
from ..domain.notes import NOTE_TEXT_LIMIT, NOTE_WRONG_REASON_LIMIT, NoteError, split_about
from ..domain.resources import REPORT_LIMITS, ResourceError, clean_report
from ..domain.text import clean_incoming, without_lone_surrogates
from ..domain.written_secrets import written_secret
from .base import AgentEvent

SIGNAL_PREFIX = "FOREMAN_SIGNAL:"
_SIGNAL_TYPES = {
    "task_created": "signal.task_created",
    "progress": "signal.progress",
    "blocker": "signal.blocker",
    "finding": "signal.finding",
    "resource": "signal.resource",
    "note": "signal.note",
    "note_wrong": "signal.note_wrong",
}

# Canonical signal type names.
SIGNAL_TASK_CREATED = "signal.task_created"
SIGNAL_PROGRESS = "signal.progress"
SIGNAL_BLOCKER = "signal.blocker"
SIGNAL_FINDING = "signal.finding"
SIGNAL_RESOURCE = "signal.resource"
SIGNAL_NOTE = "signal.note"
SIGNAL_NOTE_WRONG = "signal.note_wrong"
SIGNAL_INVALID = "signal.invalid"
SIGNAL_UNKNOWN = "signal.unknown"


def extract_signal_events(
    text: str,
    *,
    timestamp: str | None = None,
) -> tuple[str, tuple[AgentEvent, ...]]:
    """Split structured signal lines from plain assistant text.

    Invalid JSON or unknown signal types are emitted as ``signal.invalid``
    or ``signal.unknown`` so they are never silently dropped. Nothing a
    signal holds makes this raise: a signal that cannot be read or checked
    is ``signal.invalid``, with a reason and what is kept of it both cut to a
    limit, and only a signal's own fields are kept.
    """

    if not text:
        return "", ()

    cleaned_lines: list[str] = []
    events: list[AgentEvent] = []
    lines = text.splitlines()
    in_fence = False
    index = 0

    while index < len(lines):
        raw_line = lines[index]
        stripped = raw_line.strip()
        if stripped.startswith(("```", "~~~")):
            # Signals quoted inside a code fence are documentation, not intent.
            in_fence = not in_fence
            cleaned_lines.append(raw_line)
            index += 1
            continue
        if in_fence or stripped.startswith(">") or not stripped.startswith(SIGNAL_PREFIX):
            cleaned_lines.append(raw_line)
            index += 1
            continue

        payload_text, consumed, too_large = _take_signal(
            stripped[len(SIGNAL_PREFIX):].strip(), lines, index + 1
        )
        if too_large:
            events.append(_too_large_event(payload_text, timestamp))
        else:
            events.append(_parse_signal_payload(payload_text, timestamp=timestamp))
        index += consumed

    cleaned_text = "\n".join(cleaned_lines).strip()
    return cleaned_text, tuple(events)


_MAX_SIGNAL_LINES = 40


class _Braces:
    """The running depth of unclosed braces and brackets, ignoring quoted strings.

    Text is fed line by line and each character is looked at once, so reading
    a signal takes time linear in its length. A line with no quote in it,
    outside a string, is counted without a loop.
    """

    __slots__ = ("depth", "in_string", "escaped")

    def __init__(self) -> None:
        self.depth = 0
        self.in_string = False
        self.escaped = False

    def feed(self, text: str) -> None:
        if not self.in_string and '"' not in text:
            self.depth += text.count("{") + text.count("[") - text.count("}") - text.count("]")
            return
        for char in text:
            if self.in_string:
                if self.escaped:
                    self.escaped = False
                elif char == "\\":
                    self.escaped = True
                elif char == '"':
                    self.in_string = False
            elif char == '"':
                self.in_string = True
            elif char in "{[":
                self.depth += 1
            elif char in "}]":
                self.depth -= 1


def _take_signal(first: str, lines: list[str], next_index: int) -> tuple[str, int, bool]:
    """A signal's text, how many lines it took, and whether it passed the memory bound.

    Pretty-printed JSON goes on over lines while braces are open (at most
    ``_MAX_SIGNAL_LINES``). The size is checked as each line is added: once
    the text is past ``MAX_SIGNAL_CHARACTERS`` no more is taken.
    """

    braces = _Braces()
    braces.feed(first)
    pieces = [first]
    size = len(first)
    consumed = 1
    while (
        braces.depth > 0
        and size <= MAX_SIGNAL_CHARACTERS
        and consumed < _MAX_SIGNAL_LINES
        and next_index + consumed - 1 < len(lines)
    ):
        line = lines[next_index + consumed - 1].strip()
        braces.feed(line)
        pieces.append(line)
        size += len(line) + 1
        consumed += 1
    text = "\n".join(pieces)
    return text, consumed, size > MAX_SIGNAL_CHARACTERS


#: How much at the start and at the end of a signal too large to read is looked at for its type.
_SEEN_WITHIN = 65_536
_FIRST_TOP_TYPE = re.compile(r'^\s*\{\s*"type"\s*:\s*"([A-Za-z_]{1,50})"\s*(?:,|\})')
_LAST_TOP_TYPE = re.compile(r',\s*"type"\s*:\s*"([A-Za-z_]{1,50})"\s*\}\s*$')


def _too_large_event(text: str, timestamp: str | None) -> AgentEvent:
    """What a line past the memory bound is: a blocker still blocks, any other is invalid.

    The text is not read as JSON; ``"type"`` is read only when it sits as
    the first or last top-level JSON key inside ``_SEEN_WITHIN`` characters
    (never inside a nested object or a string value). A blocker too large
    to read blocks the task (the agent said it could not go on), and any
    other signal is recorded as invalid, with its type when it can be seen.
    """

    reason = f"the signal is longer than {MAX_SIGNAL_CHARACTERS} characters"
    match = _FIRST_TOP_TYPE.match(text[:_SEEN_WITHIN]) or _LAST_TOP_TYPE.search(
        text[max(0, len(text) - _SEEN_WITHIN) :]
    )
    seen = match.group(1) if match else None
    if seen == "blocker":
        return _event(
            SIGNAL_BLOCKER,
            {"message": f"a blocker too large to read ({reason}); the task is blocked"},
            timestamp,
        )
    if seen is not None:
        return _rejected(_SIGNAL_TYPES.get(seen, f"signal.{seen}"), reason, timestamp)
    return _invalid_event(text, timestamp, reason)


#: The longest a signal's raw line may be, in characters. It is a bound
#: against memory only, far above what any field allows (a finding's fields
#: come to at most about 41,000 characters, and JSON may write one of them as
#: twelve): the size of each field is checked after it is decoded. A signal
#: past it is not read as JSON (``_too_large_event``).
MAX_SIGNAL_CHARACTERS = 8 * 1024 * 1024
#: The longest a recorded reason, and what is kept of a signal that could not
#: be read, may be (ADR-0045 section 2, rule 2 of FOR-143).
MAX_REASON_CHARACTERS = 500
MAX_KEPT_CHARACTERS = 1_000

#: The task types ``task_created`` may name.
_TASK_TYPES = ("feature", "fix", "refactor", "docs", "spike", "chore")


@dataclass(frozen=True, slots=True)
class _Field:
    """One field of a signal: whether it is required, and its longest text."""

    required: bool
    limit: int
    #: True: a text past ``limit`` makes the signal invalid (a finding's
    #: fields). False: it is cut, with a note, and the signal is read.
    hard: bool = False
    #: True: a list of texts is accepted and joined into lines.
    lines: bool = False


#: Each signal's fields; nothing else of a signal is stored. Every field is
#: text. Only a finding's fields have hard limits: a long ``message``,
#: ``description`` or ``criteria`` is cut with a note, so a signal that worked
#: before still works.
SIGNAL_FIELDS: dict[str, dict[str, _Field]] = {
    SIGNAL_TASK_CREATED: {
        "title": _Field(True, FIELD_LIMITS["title"]),
        "task_type": _Field(False, 50),
        "description": _Field(True, FIELD_LIMITS["detail"]),
        "criteria": _Field(True, FIELD_LIMITS["detail"], lines=True),
    },
    SIGNAL_PROGRESS: {"message": _Field(True, FIELD_LIMITS["detail"])},
    SIGNAL_BLOCKER: {"message": _Field(True, FIELD_LIMITS["detail"])},
    SIGNAL_FINDING: {
        "title": _Field(True, FIELD_LIMITS["title"], hard=True),
        "severity": _Field(True, 50, hard=True),
        "detail": _Field(True, FIELD_LIMITS["detail"], hard=True),
        "evidence": _Field(True, FIELD_LIMITS["evidence"], hard=True),
        "path": _Field(False, FIELD_LIMITS["path"], hard=True),
        # A note tied to the finding ("until this is fixed, ..."), ADR-0053
        # decision 7; the engine refuses it where notes are off.
        "note": _Field(False, NOTE_TEXT_LIMIT, hard=True),
    },
    # A resource the agent made outside its working copy (ADR
    # agents-report-resources).
    SIGNAL_RESOURCE: {
        name: _Field(name != "secret_ref", limit, hard=True) for name, limit in REPORT_LIMITS.items()
    },
    SIGNAL_NOTE: {
        "text": _Field(True, NOTE_TEXT_LIMIT, hard=True),
        "about": _Field(True, 300, hard=True),
        "until": _Field(False, 50, hard=True),
    },
    SIGNAL_NOTE_WRONG: {
        "note": _Field(True, 100, hard=True),
        "reason": _Field(True, NOTE_WRONG_REASON_LIMIT, hard=True),
    },
}


def _cut(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, ending with ``…`` when it was cut."""

    return text if len(text) <= limit else text[: limit - 1] + "…"


def _cut_with_note(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, ending with a note that it was cut."""

    if len(text) <= limit:
        return text
    note = f" [cut at {limit} characters]"
    return text[: limit - len(note)].rstrip() + note


def _cut_lines(text: str, limit: int) -> str:
    """Lines of text (criteria) cut to ``limit`` characters at a line break.

    No note is added to the criteria themselves so every kept line remains a
    criterion; the caller records the cut in ``description``. Text with no
    line break within the limit is cut where it is.
    """

    if len(text) <= limit:
        return text
    head = text[:limit]
    if text[limit : limit + 1] != "\n":
        at = head.rfind("\n")
        if at > 0:
            head = head[:at]
    return head.rstrip()


def _parse_signal_payload(
    payload_text: str,
    *,
    timestamp: str | None,
) -> AgentEvent:
    """One signal's event: the signal, or ``signal.invalid`` / ``signal.unknown``.

    Never raises: any error in reading or checking a signal (a number with
    too many digits, very deep nesting, a field of an unexpected type) makes
    it ``signal.invalid``, and the step carries on.
    """

    try:
        return _read_signal(payload_text, timestamp=timestamp)
    except Exception as exc:  # noqa: BLE001 - a bad signal never fails a step
        return _invalid_event(
            payload_text, timestamp, f"could not be read ({type(exc).__name__})"
        )


def _read_signal(payload_text: str, *, timestamp: str | None) -> AgentEvent:
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        return _invalid_event(payload_text, timestamp, "invalid JSON")
    except (ValueError, RecursionError) as exc:
        # A number with too many digits, or nesting too deep to read.
        return _invalid_event(
            payload_text, timestamp, f"could not be read ({type(exc).__name__})"
        )
    if not isinstance(payload, dict):
        return _invalid_event(payload_text, timestamp, "a signal is a JSON object")
    raw_type = payload.get("type")
    if not isinstance(raw_type, str):
        return _invalid_event(payload_text, timestamp, "a signal's 'type' must be text")
    # Half of a surrogate pair cannot be stored; it is replaced as it comes in.
    signal_name = without_lone_surrogates(raw_type)
    signal_type = _SIGNAL_TYPES.get(signal_name)
    if signal_type is None:
        return _event(
            SIGNAL_UNKNOWN,
            {"type": _cut(signal_name, 100), "reason": "unknown signal type"},
            timestamp,
        )
    fields = SIGNAL_FIELDS[signal_type]
    if signal_type == SIGNAL_RESOURCE:
        others = {name: value for name, value in payload.items() if name not in fields}
        if found := written_secret(json.dumps(others)):
            return _rejected(
                signal_type,
                f"resource holds a secret written out ({found}): give where it is kept as 'secret_ref', never its value",
                timestamp,
            )
    kept: dict[str, Any] = {}
    cut_lines_notes: list[str] = []
    for name, field in fields.items():
        value = payload.get(name)
        if value is None:
            continue
        if field.lines and isinstance(value, list) and all(isinstance(item, str) for item in value):
            value = "\n".join(value)
        if not isinstance(value, str):
            return _rejected(signal_type, f"{signal_name}'s {name!r} must be text", timestamp)
        if len(value) > field.limit:
            if field.hard:
                return _rejected(
                    signal_type,
                    f"{signal_name}'s {name!r} is {len(value)} characters long; "
                    f"the limit is {field.limit}",
                    timestamp,
                )
            if field.lines:
                value = _cut_lines(value, field.limit)
                cut_lines_notes.append(f"[{name} cut at {field.limit} characters]")
            else:
                value = _cut_with_note(value, field.limit)
        kept[name] = clean_incoming(value)
    if cut_lines_notes and (kept.get("description") or "").strip():
        desc_limit = fields["description"].limit if "description" in fields else FIELD_LIMITS["detail"]
        suffix = "\n\n" + " ".join(cut_lines_notes)
        desc = kept["description"]
        cut_marker = f" [cut at {desc_limit} characters]"
        if len(desc) + len(suffix) <= desc_limit:
            kept["description"] = desc + suffix
        elif desc.endswith(cut_marker):
            room = max(0, desc_limit - len(cut_marker) - len(suffix))
            kept["description"] = desc[:room].rstrip() + cut_marker + suffix
        else:
            kept["description"] = desc[: max(0, desc_limit - len(suffix))].rstrip() + suffix
    error = _VALIDATORS[signal_type](kept)
    if error:
        return _rejected(signal_type, error, timestamp)
    return _event(signal_type, kept, timestamp)


def _event(event_type: str, payload: dict[str, Any], timestamp: str | None) -> AgentEvent:
    if timestamp is None:
        return AgentEvent(event_type, payload=payload)
    return AgentEvent(event_type, payload=payload, timestamp=timestamp)


#: A signal that means to report a resource, in text that is not valid JSON.
_MEANS_RESOURCE = re.compile(r"""type["']?\s*[:=]\s*["']?resource\b""")


def _invalid_event(raw: str, timestamp: str | None, reason: str) -> AgentEvent:
    if _MEANS_RESOURCE.search(raw):
        # Its text may hold a secret that nothing in it says is one: none of it is kept.
        return _rejected(SIGNAL_RESOURCE, reason, timestamp)
    payload = {
        "raw": _cut(without_lone_surrogates(raw[: MAX_KEPT_CHARACTERS + 1]), MAX_KEPT_CHARACTERS),
        "reason": _cut(reason, MAX_REASON_CHARACTERS),
    }
    return _event(SIGNAL_INVALID, payload, timestamp)


def _rejected(signal_type: str, reason: str, timestamp: str | None) -> AgentEvent:
    """``signal.invalid`` for a signal whose fields are wrong, naming what is wrong."""

    invalid = {
        "signal": signal_type.removeprefix("signal."),
        "reason": _cut(reason, MAX_REASON_CHARACTERS),
    }
    return _event(SIGNAL_INVALID, invalid, timestamp)


# Each validator is given only the signal's own fields, each already text
# within its limit (``SIGNAL_FIELDS``), and returns why the signal is
# invalid, or None.


def validate_task_created_payload(payload: dict[str, Any]) -> str | None:
    """Required: title, description, criteria. Optional: task_type, one of ``_TASK_TYPES``."""

    for name in ("title", "description", "criteria"):
        if not (payload.get(name) or "").strip():
            return f"task_created missing required {name!r}"
    task_type = payload.get("task_type")
    if task_type is not None and task_type not in _TASK_TYPES:
        return f"task_created has invalid task_type {_cut(task_type, 50)!r}"
    return None


def validate_progress_payload(payload: dict[str, Any]) -> str | None:
    """Required: message."""

    if not (payload.get("message") or "").strip():
        return "progress missing required 'message'"
    return None


def validate_blocker_payload(payload: dict[str, Any]) -> str | None:
    """Required: message."""

    if not (payload.get("message") or "").strip():
        return "blocker missing required 'message'"
    return None


def validate_finding_payload(payload: dict[str, Any]) -> str | None:
    """Validate signal.finding payload (ADR-0045 section 2).

    Required: title (with something visible in it), severity (S1 to S4),
    detail and evidence. Optional: path. Every text field is text, and no
    longer than its limit (``FIELD_LIMITS``): past one, the signal is invalid,
    naming the field and the limit.
    """

    for name in ("title", "detail", "evidence"):
        if name not in payload:
            return f"finding missing required {name!r}"
    for name in ("title", "detail", "evidence", "path"):
        reason = too_long(name, payload.get(name))
        if reason:
            return reason
    if not has_visible(payload.get("title")):
        return "finding's 'title' has nothing visible in it"
    for name in ("detail", "evidence"):
        if not str(payload.get(name) or "").strip():
            return f"finding missing required {name!r}"
    severity = str(payload.get("severity") or "").strip().upper()
    if severity not in SEVERITIES:
        return (
            f"finding has invalid severity {_cut(str(payload.get('severity')), 50)!r} "
            f"(expected one of: {', '.join(SEVERITIES)})"
        )
    return None


def validate_resource_payload(payload: dict[str, Any]) -> str | None:
    """Required: name, where, remove_how. Optional: secret_ref. None of them holds a secret.

    Whether the name is free is the engine's to check: it knows the project.
    """

    try:
        clean_report(payload)
    except ResourceError as exc:
        return str(exc)
    return None


def validate_note_payload(payload: dict[str, Any]) -> str | None:
    """Required: text (something visible), about (``project``, ``worker``, ``backend`` or ``resource:<name>``). Optional: until, a date or a time.

    Whether the date is still to come, and what ``worker``, ``backend`` or
    the resource's name stand for, is the engine's to check: it knows the run.
    """

    if not has_visible(payload.get("text")):
        return "note missing required 'text'"
    try:
        split_about(payload.get("about"))
    except NoteError as exc:
        return f"note's 'about': {exc}"
    until = (payload.get("until") or "").strip()
    if until:
        try:
            date.fromisoformat(until)
        except ValueError:
            if parse_time(until) is None:
                return f"note's 'until' is not a date (2026-12-31) or a time: {_cut(until, 50)!r}"
    return None


def validate_note_wrong_payload(payload: dict[str, Any]) -> str | None:
    """Required: note (its key, ``FOR-N3``) and reason."""

    if not (payload.get("note") or "").strip():
        return "note_wrong missing required 'note'"
    if not has_visible(payload.get("reason")):
        return "note_wrong missing required 'reason'"
    return None


_VALIDATORS: dict[str, Any] = {
    SIGNAL_TASK_CREATED: validate_task_created_payload,
    SIGNAL_PROGRESS: validate_progress_payload,
    SIGNAL_BLOCKER: validate_blocker_payload,
    SIGNAL_FINDING: validate_finding_payload,
    SIGNAL_RESOURCE: validate_resource_payload,
    SIGNAL_NOTE: validate_note_payload,
    SIGNAL_NOTE_WRONG: validate_note_wrong_payload,
}
